"""Single local meeting. Audio capture continues while inference processes snapshots."""
from collections import deque
from dataclasses import asdict, replace
from datetime import datetime, timezone
import json
import re
from threading import Condition, Event, Thread
from time import monotonic
from uuid import uuid4

from .audio import COMBINED, frames
from .captions import INPUT_ROLES, Options, Paragraph, RATE, Segmenter, markdown
from .engines import DemoModels, LocalModels, ROOT, SpeechDetector

MAX_QUEUED_FINALS = 16
PAGE_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


class Meeting:
    def __init__(self, directory=ROOT / "meetings", frame_source=frames, model_factory=None):
        self.directory = directory
        self.frame_source = frame_source
        self.model_factory = model_factory
        self.cv = Condition()
        self.revision = 0
        self.state = "idle"
        self.detail = ""
        self.run_id = None
        self.options = Options(("it", "vi"), ("it", "en", "vi"), None, "live")
        self.paragraphs = []
        self.drafts = {}
        self.export = None
        self.capture_source = None
        self.source = "demo"
        self.debug = False

    def changed(self):
        self.revision += 1
        self.cv.notify_all()

    def snapshot(self, after=None, timeout=12):
        with self.cv:
            if after == self.revision:
                self.cv.wait_for(lambda: self.revision != after, timeout)
            state = {"revision": self.revision, "run": self.run_id, "state": self.state,
                     "detail": self.detail, "options": asdict(self.options), "source": self.source,
                     "paragraphs": [p.view() for p in self.paragraphs], "draft": self.drafts.get(None),
                     "export": self.export, "capture_source": self.capture_source}
            if self.source == COMBINED:
                state["drafts"] = list(self.drafts.values())
            if self.debug:
                markers = [*self.final_english, *self.draft_english.values()]
                state["english_publications"] = [dict(marker) for marker in markers]
            return state

    def start(self, source, options, device="cuda", debug=False):
        with self.cv:
            if self.state not in ("idle", "finished", "error"):
                raise ValueError("A meeting is already active")
            self.run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid4().hex[:10]
            self.capture_source = None
            self.source, self.options, self.debug = source, options, debug
            self.state, self.detail = "loading", "Preparing audio and models"
            self.stop_event = Event()
            self.segmenters = {}
            self.final_jobs = deque()
            self.draft_jobs = {}
            self.paragraphs = []
            self.drafts.clear()
            self.export = None
            self.final_english = []
            self.draft_english = {}
            self.english_revisions = set()
            self.browser_receipts = set()
            self.input_done = False
            self.capture_error = None
            self.generation = 0
            self.open_starts = {}
            self.previous_languages = {}
            self.started = monotonic()
            self.events = None
            self.pending_events = []
            self._log("start", run=self.run_id, source=source, device=device,
                      models="scripted" if source == "demo" else "whisper/nllb",
                      options=asdict(options), debug=debug)
            self.changed()
            Thread(target=self._run, args=(device,), daemon=True).start()
            return self.snapshot()

    def configure(self, options, run_id):
        with self.cv:
            self._check_run(run_id)
            if self.state not in ("loading", "listening"):
                raise ValueError("The meeting is no longer listening")
            if self.options.allowed != options.allowed:
                raise ValueError("Choose spoken languages before starting the meeting")
            if self.options.shared != options.shared:
                raise ValueError("Choose the shared language before starting the meeting")
            if options == self.options:
                return
            previous = self.options
            self.generation += 1
            self.options = options
            self.drafts.clear()
            self.draft_english.clear()
            for audio_input, segmenter in self.segmenters.items():
                self._queue(audio_input, segmenter.current())
            self.changed()
            self._log("configure", previous=asdict(previous), options=asdict(options),
                      revision=self.revision)

    def stop(self, run_id):
        with self.cv:
            self._check_run(run_id)
            if self.state in ("loading", "listening"):
                self.state, self.detail = "stopping", "Finishing the last speech chunk"
                self.stop_event.set()
                self.changed()

    def _check_run(self, run_id):
        if self.run_id is None or self.run_id != run_id:
            raise ValueError("This meeting has changed. Refresh and try again.")

    def observe_caption(self, run_id, revision, page):
        received = monotonic()
        with self.cv:
            self._check_run(run_id)
            if (not self.debug or type(revision) is not int or revision not in self.english_revisions
                    or not isinstance(page, str) or not PAGE_ID.fullmatch(page)):
                raise ValueError("Invalid English caption observation")
            receipt = (page, revision)
            if receipt in self.browser_receipts:
                return
            record = {"event": "browser_observation", "elapsed": received - self.started,
                      "revision": revision, "page": page}
            # The current debug run can still be on screen after its event writer closes.
            with (self.directory / self.run_id / "events.jsonl").open("a", encoding="utf8") as events:
                print(json.dumps(record), file=events)
            self.browser_receipts.add(receipt)

    def _log(self, event, *, published=False, elapsed=None, **fields):
        with self.cv:
            if elapsed is None:
                elapsed = round(monotonic() - self.started, 3)
            record = {"elapsed": elapsed, "event": event, **fields}
            if published:
                record.update(presented=elapsed, revision=self.revision)
            if self.events is None:
                self.pending_events.append(record)
            else:
                print(json.dumps(record, ensure_ascii=False), file=self.events, flush=True)

    def _queue(self, audio_input, chunk):
        if chunk is None:
            return
        job = (audio_input, chunk, self.options, self.generation)
        if chunk.final:
            self.open_starts.pop(audio_input, None)
            self.draft_jobs.pop(audio_input, None)
            self.final_jobs.append(job)
            if len(self.final_jobs) >= MAX_QUEUED_FINALS and self.capture_error is None:
                self.capture_error = "Inference fell behind capture. Try hybrid mode or a faster device."
                self.stop_event.set()
        else:
            self.open_starts[audio_input] = chunk.start
            self.draft_jobs[audio_input] = job
        self.cv.notify_all()

    def _capture_route(self, source):
        with self.cv:
            self.capture_source = source
            self.changed()

    def _capture(self):
        try:
            with self.cv:
                if self.stop_event.is_set():
                    return
                self._log("capture_start", elapsed=monotonic() - self.started)
            if self.frame_source is frames:
                capture = frames(self.source, self.stop_event, on_route=self._capture_route)
            else:
                capture = self.frame_source(self.source, self.stop_event)
            for frame in capture:
                audio_input, pcm = frame if self.source == COMBINED else (None, frame)
                with self.cv:
                    self._queue(audio_input, self.segmenters[audio_input].feed(pcm))
                    if self.stop_event.is_set():
                        break
        except Exception as error:
            with self.cv:
                if self.capture_error is None:
                    self.capture_error = str(error) or type(error).__name__
        finally:
            with self.cv:
                for audio_input, segmenter in self.segmenters.items():
                    self._queue(audio_input, segmenter.finish())
                self.input_done = True
                self.state, self.detail = "stopping", "Finishing the last speech chunk"
                self.changed()

    def _process(self, model, audio_input, chunk, options, generation):
        previous = self.previous_languages.get(audio_input)
        recognition_options = options
        if audio_input is not None and options.lock is None:
            language = options.allowed[0] if audio_input == "desktop" else options.allowed[-1]
            recognition_options = replace(options, allowed=(language,))
        lang, text, scores, reason = model.recognize(chunk, recognition_options, previous)
        if recognition_options is not options:
            reason = "configured input language"
        texts = {lang: text} if text else {}
        timing = {"start": chunk.start / RATE, "end": (chunk.start + len(chunk.pcm) // 2) / RATE,
                  "final": chunk.final}
        if audio_input is not None:
            timing["input"] = audio_input

        def current():
            return chunk.final or (generation == self.generation and
                                   chunk.start == self.open_starts.get(audio_input))

        def publish(event, caption, target=None, **fields):
            with self.cv:
                visible = current()
                if visible and (target is None or caption):
                    if target is None:
                        self.draft_english.pop(audio_input, None)
                    if chunk.final:
                        if target is None:
                            self.drafts.pop(audio_input, None)
                            if caption:
                                last = self.paragraphs[-1] if self.paragraphs else None
                                if last is None or (last.lang, last.input) != (lang, audio_input):
                                    self.paragraphs.append(Paragraph(lang, chunk.start, input=audio_input))
                                self.previous_languages[audio_input] = lang
                        if caption:
                            self.paragraphs[-1].append({target or lang: caption})
                    elif text:
                        draft = {"lang": lang, "start": timing["start"], "texts": dict(texts)}
                        if audio_input is not None:
                            draft["input"] = audio_input
                        self.drafts[audio_input] = draft
                    else:
                        self.drafts.pop(audio_input, None)
                    self.changed()
                    if self.debug and (target or lang) == "en" and caption and caption.strip():
                        self._mark_english(caption, timing)
                if target is not None:
                    fields["target"] = target
                if self.debug:
                    fields["text"] = caption
                self._log(event, **timing, language=lang, published=visible and bool(caption), **fields)
                return visible

        if not publish("recognition", text, scores=scores, reason=reason):
            return
        if not text or (not chunk.final and options.mode != "live"):
            return
        targets = [options.shared]
        if audio_input == "mic" and len(options.allowed) == 2 and options.allowed[0] != options.shared:
            targets.append(options.allowed[0])
        for target in targets:
            if target == lang:
                continue
            with self.cv:
                if not current():
                    return
            texts[target] = model.translate(text, lang, target)
            publish("translation", texts[target], target=target)

    def _mark_english(self, caption, timing):
        marker = {**timing, "revision": self.revision, "paragraph": None, "offset": 0,
                  "length": len(caption)}
        if timing["final"]:
            caption = caption.strip()
            marker.update(paragraph=len(self.paragraphs) - 1, length=len(caption),
                          offset=len(self.paragraphs[-1].texts["en"]) - len(caption))
            self.final_english.append(marker)
        else:
            self.draft_english[timing.get("input")] = marker
        self.english_revisions.add(self.revision)

    def _run(self, device):
        capture = None
        error = None
        try:
            run_dir = self.directory / self.run_id
            run_dir.mkdir(parents=True)
            with (run_dir / "events.jsonl").open("a", encoding="utf8") as events:
                with self.cv:
                    self.events = events
                    for record in self.pending_events:
                        print(json.dumps(record, ensure_ascii=False), file=events, flush=True)
                    self.pending_events.clear()
                try:
                    if not self.stop_event.is_set():
                        if self.model_factory:
                            model = self.model_factory()
                        else:
                            model = DemoModels() if self.source == "demo" else LocalModels(device)
                        if self.source == COMBINED:
                            segmenters = {
                                audio_input: Segmenter(
                                    speech_detector=SpeechDetector() if self.model_factory is None else None,
                                    max_seconds=5,
                                )
                                for audio_input in INPUT_ROLES
                            }
                        else:
                            segmenters = {None: Segmenter()}
                        with self.cv:
                            self.segmenters = segmenters
                            if not self.stop_event.is_set():
                                capture_thread = Thread(target=self._capture, daemon=True)
                                capture_thread.start()
                                capture = capture_thread
                                self.state, self.detail = "listening", ""
                                self.changed()
                    while capture is not None:
                        with self.cv:
                            self.cv.wait_for(lambda: self.final_jobs or self.draft_jobs or self.input_done)
                            if self.final_jobs:
                                job = self.final_jobs.popleft()
                            elif self.draft_jobs:
                                first = next(iter(self.draft_jobs))
                                job = self.draft_jobs.pop(first)
                            else:
                                break
                        self._process(model, *job)
                    if self.capture_error is not None:
                        raise RuntimeError(self.capture_error)
                except Exception as exc:
                    error = str(exc) or type(exc).__name__
                    with self.cv:
                        self.stop_event.set()
                        self.state, self.detail = "stopping", "Finishing the last speech chunk"
                        self.changed()
                        self._log("error", category=type(exc).__name__)
                finally:
                    self.stop_event.set()
                    if capture:
                        capture.join()
                    if self.paragraphs:
                        path = run_dir / "transcript.md"
                        path.write_text(markdown(self.paragraphs, self.run_id), encoding="utf8")
                        with self.cv:
                            self.export = path.relative_to(self.directory.parent).as_posix()
                    self._log("stop", paragraphs=len(self.paragraphs))
        except Exception as exc:
            error = error or str(exc) or type(exc).__name__
        with self.cv:
            self.events = None
            self.pending_events.clear()
            self.final_jobs.clear()
            self.draft_jobs.clear()
            self.drafts.clear()
            self.draft_english.clear()
            self.state = "error" if error is not None else "finished"
            self.detail = error or ("Transcript saved" if self.export else "No speech captured")
            self.changed()
