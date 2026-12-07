import json
from pathlib import Path
from queue import Empty, Queue
from struct import pack, unpack_from
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch

from backend.app.captions import FRAME_BYTES, Options, choose_language
from backend.app.meeting import Meeting


TIMEOUT = 4
OPTIONS = Options(("it", "vi"), ("it", "en", "vi"), None, "live")
SCRATCH = Path(__file__).resolve().parents[2] / ".scratch"


class Capture:
    def __init__(self):
        self.commands = Queue()
        self.closed = Event()
        self.source = None

    def __call__(self, source, stop):
        self.source = source
        try:
            while not stop.is_set():
                try:
                    frames, done = self.commands.get(timeout=0.05)
                except Empty:
                    continue
                if frames is None:
                    return
                if isinstance(frames, Exception):
                    raise frames
                yield from frames
                done.set()
        finally:
            self.closed.set()

    def send(self, *batches, input=None):
        frames = [pack("<h", level) * (FRAME_BYTES // 2)
                  for level, count in batches for _ in range(count)]
        if input is not None:
            frames = [(input, pcm) for pcm in frames]
        done = Event()
        self.commands.put((frames, done))
        if not done.wait(TIMEOUT):
            raise AssertionError("Capture did not consume the frames")

    def close(self, error=None):
        self.commands.put((error, None))


class CaptionModels:
    def __init__(self):
        self.recognitions = []
        self.translations = []
        self.translation_started = Event()
        self.release_translation = Event()
        self.block_text = None

    def recognize(self, chunk, options, previous):
        frame_levels = [unpack_from("<h", chunk.pcm, offset)[0]
                        for offset in range(0, len(chunk.pcm), FRAME_BYTES)]
        levels = [level for level in frame_levels if level]
        marker = levels[0]
        scores = {"it": 0.9, "vi": 0.1}
        if marker == 2000:
            scores = {"it": 0.1, "vi": 0.9}
        elif marker == 3000:
            scores = {"it": 0.45, "vi": 0.55}
        elif marker == 4000:
            # The mixed-input run repeatedly favored Italian among the allowed languages.
            scores = {"it": 0.005455152, "vi": 0.000892134}
        lang, reason = choose_language(scores, options.allowed, previous, options.lock)
        stage = "final" if chunk.final else f"draft-{len(levels)}"
        self.recognitions.append((lang, marker, stage, reason))
        return lang, f"{lang} {marker} {stage}", scores, reason

    def translate(self, text, source, target):
        self.translations.append((text, source, target))
        if text == self.block_text:
            self.translation_started.set()
            if not self.release_translation.wait(TIMEOUT):
                raise TimeoutError("Test did not release the old translation")
        return f"{target}({text})"


class MeetingTestCase(unittest.TestCase):
    def setUp(self):
        SCRATCH.mkdir(exist_ok=True)
        directory = TemporaryDirectory(prefix="meeting-test-", dir=SCRATCH)
        self.addCleanup(directory.cleanup)
        self.capture = Capture()
        self.model = CaptionModels()
        self.directory = Path(directory.name) / "meetings"
        self.meeting = Meeting(self.directory, self.capture, lambda: self.model)
        self.addCleanup(self.finish_meeting)

    def finish_meeting(self):
        self.model.release_translation.set()
        state = self.meeting.snapshot()
        if state["state"] in {"loading", "listening", "stopping"}:
            self.meeting.stop(state["run"])
            self.capture.close()
            self.terminal()

    def start(self, options=OPTIONS, source="clip:it", debug=False):
        self.meeting.start(source, options, device="cpu", debug=debug)
        return self.until(lambda state: state["state"] == "listening")

    def until(self, predicate):
        deadline = monotonic() + TIMEOUT
        state = self.meeting.snapshot()
        while not predicate(state):
            remaining = deadline - monotonic()
            if remaining <= 0:
                self.fail(f"Timed out waiting for meeting state. Last state: {state}")
            state = self.meeting.snapshot(state["revision"], timeout=remaining)
        return state

    def terminal(self):
        return self.until(lambda state: state["state"] in {"finished", "error"})

    def events(self, state):
        path = self.directory / state["run"] / "events.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class MeetingLifecycleTests(MeetingTestCase):
    def test_combined_capture_finalizes_microphone_while_desktop_speech_continues(self):
        self.start(Options(("it", "en"), ("it", "en"), None, "live"),
                   source="desktop-and-mic", debug=True)
        self.capture.send((1000, 10), input="mic")
        self.capture.send((2000, 10), input="desktop")
        self.until(lambda state: {draft["input"] for draft in state.get("drafts", [])}
                   == {"desktop", "mic"})

        self.capture.send((0, 6), input="mic")
        state = self.until(lambda state: state["paragraphs"] and
                           "it" in state["paragraphs"][0]["texts"])
        self.assertEqual(state["paragraphs"][0]["texts"],
                         {"en": "en 1000 final", "it": "it(en 1000 final)"})
        self.assertEqual([draft["input"] for draft in state["drafts"]], ["desktop"])
        self.assertEqual({marker["input"] for marker in state["english_publications"]},
                         {"desktop", "mic"})
        self.capture.close()
        state = self.terminal()
        self.assertEqual(state["state"], "finished")
        self.assertEqual(state["paragraphs"][1]["texts"],
                         {"it": "it 2000 final", "en": "en(it 2000 final)"})
        self.assertEqual(state["drafts"], [])

    def test_switches_to_italian_when_italian_clearly_leads_the_allowed_scores(self):
        self.start()
        self.capture.send((2000, 3), (0, 6))
        self.until(lambda state: state["paragraphs"] and "en" in state["paragraphs"][0]["texts"])

        self.capture.send((4000, 10))
        draft = self.until(lambda state: state["draft"] and "en" in state["draft"]["texts"])["draft"]
        self.assertEqual(draft["texts"], {"it": "it 4000 draft-10", "en": "en(it 4000 draft-10)"})
        self.capture.close()
        state = self.terminal()
        self.assertEqual([p["lang"] for p in state["paragraphs"]], ["vi", "it"])
        self.assertEqual(state["paragraphs"][1]["texts"]["en"], "en(it 4000 final)")

    def test_samples_use_local_model_boundary_and_demo_uses_scripted_captions(self):
        self.meeting = Meeting(self.directory, self.capture)
        with patch("backend.app.meeting.LocalModels", return_value=self.model) as local_model:
            self.start(source="clip:it")
            self.capture.send((1000, 3))
            self.capture.close()
            sample = self.terminal()
            local_model.assert_called_once_with("cpu")

            self.start(source="demo")
            self.capture.send((1000, 3))
            self.capture.close()
            demo = self.terminal()
            local_model.assert_called_once_with("cpu")

        self.assertEqual(sample["state"], "finished")
        self.assertEqual(sample["paragraphs"][0]["texts"]["en"], "en(it 1000 final)")
        self.assertEqual(demo["state"], "finished")
        self.assertEqual(demo["paragraphs"][0]["texts"]["en"], "Let's check the delivery dates.")

    def test_pauses_and_ambiguous_chunks_keep_the_turn_then_return_starts_a_new_paragraph(self):
        self.start()
        # The second chunk slightly favors Vietnamese. The open Italian turn breaks the tie.
        self.capture.send((1000, 3), (0, 6), (3000, 3), (0, 6), (2000, 3), (0, 6), (1000, 3))
        self.capture.close()
        state = self.terminal()
        self.assertEqual(state["state"], "finished")
        self.assertEqual(self.capture.source, "clip:it")
        self.assertIsNone(state["draft"])
        paragraphs = state["paragraphs"]
        self.assertEqual([p["lang"] for p in paragraphs], ["it", "vi", "it"])
        self.assertEqual([p["texts"]["en"] for p in paragraphs], [
            "en(it 1000 final) en(it 3000 final)", "en(vi 2000 final)", "en(it 1000 final)",
        ])
        self.assertEqual([set(p["texts"]) for p in paragraphs], [
            {"it", "en"}, {"vi", "en"}, {"it", "en"},
        ])
        self.assertEqual(self.model.translations, [
            ("it 1000 final", "it", "en"), ("it 3000 final", "it", "en"),
            ("vi 2000 final", "vi", "en"), ("it 1000 final", "it", "en"),
        ])
        self.assertEqual([p["start"] for p in paragraphs], [0, 1.8, 2.7])

        transcript = (self.directory.parent / state["export"]).read_text(encoding="utf-8")
        headings = [line for line in transcript.splitlines() if line.startswith("## ")]
        self.assertEqual(headings, ["## 00:00 · Italiano", "## 00:01 · Tiếng Việt", "## 00:02 · Italiano"])
        self.assertIn("it 1000 final it 3000 final", transcript)
        self.assertIn("en(vi 2000 final)", transcript)

        events = self.events(state)
        recognition = [event for event in events if event["event"] == "recognition"]
        self.assertEqual(recognition[1]["scores"], {"it": 0.45, "vi": 0.55})
        self.assertIn("ambiguous", recognition[1]["reason"])
        self.assertTrue(all("text" not in event for event in events))
        self.assertNotIn("it 1000 final", json.dumps(events))

    def test_mid_chunk_lock_replaces_draft_and_discards_in_flight_translation(self):
        state = self.start()
        run = state["run"]
        self.capture.send((1000, 3), (0, 6))
        previous = self.until(lambda state: state["paragraphs"] and
                              "en" in state["paragraphs"][0]["texts"])["paragraphs"]

        self.capture.send((1000, 10))
        first = self.until(lambda state: state["draft"] and "en" in state["draft"]["texts"])["draft"]
        self.assertEqual(first["texts"], {
            "it": "it 1000 draft-10", "en": "en(it 1000 draft-10)",
        })
        self.capture.send((1000, 10))
        second = self.until(lambda state: state["draft"] and
                            state["draft"]["texts"].get("en") == "en(it 1000 draft-20)")["draft"]
        self.assertEqual(second["start"], first["start"])
        self.assertEqual(second["texts"], {
            "it": "it 1000 draft-20", "en": "en(it 1000 draft-20)",
        })

        self.model.block_text = "it 1000 draft-30"
        self.capture.send((1000, 10))
        self.assertTrue(self.model.translation_started.wait(TIMEOUT))
        self.meeting.configure(Options(OPTIONS.allowed, OPTIONS.panes, "vi", "live"), run)
        # Capture is still consuming frames while the model is blocked on the old draft.
        self.capture.send((1000, 1))
        self.model.release_translation.set()
        locked = self.until(lambda state: state["draft"] and state["draft"]["lang"] == "vi" and
                            "en" in state["draft"]["texts"])
        self.assertEqual(locked["draft"]["start"], first["start"])
        self.assertEqual(locked["draft"]["texts"], {
            "vi": "vi 1000 draft-30", "en": "en(vi 1000 draft-30)",
        })
        self.assertEqual(locked["paragraphs"], previous)
        stale = [event for event in self.events(locked) if event["event"] == "translation"
                 and event["language"] == "it" and event["end"] == 3.9]
        self.assertEqual(len(stale), 1)
        self.assertNotIn("presented", stale[0])
        self.meeting.stop(run)
        state = self.terminal()
        self.assertEqual(state["state"], "finished")
        self.assertTrue(self.capture.closed.is_set())
        self.assertIsNone(state["draft"])
        self.assertEqual(state["paragraphs"][0], previous[0])
        self.assertEqual(state["paragraphs"][1]["texts"]["en"], "en(vi 1000 final)")

    def test_shared_language_is_the_only_target_and_passes_through_when_spoken(self):
        self.start(Options(OPTIONS.allowed, ("it", "vi"), None, "live", shared="it"))
        self.capture.send((2000, 10))
        draft = self.until(lambda state: state["draft"] and "it" in state["draft"]["texts"])["draft"]
        self.assertEqual(draft["texts"], {"vi": "vi 2000 draft-10", "it": "it(vi 2000 draft-10)"})
        self.capture.send((0, 6), (1000, 3))
        self.capture.close()
        end = self.terminal()
        self.assertEqual(end["state"], "finished")
        self.assertEqual([p["texts"] for p in end["paragraphs"]], [
            {"vi": "vi 2000 final", "it": "it(vi 2000 final)"}, {"it": "it 1000 final"},
        ])
        self.assertEqual(self.model.translations, [
            ("vi 2000 draft-10", "vi", "it"), ("vi 2000 final", "vi", "it"),
        ])

    def test_hybrid_publishes_only_the_source_until_stop_finalizes(self):
        state = self.start(Options(("vi",), ("en",), None, "hybrid"), source="pulse:fixture", debug=True)
        self.capture.send((2000, 10))
        draft = self.until(lambda state: state["draft"])["draft"]
        self.assertEqual(draft["texts"], {"vi": "vi 2000 draft-10"})
        self.assertEqual(self.model.translations, [])
        self.meeting.stop(state["run"])
        state = self.terminal()
        self.assertEqual(state["state"], "finished")
        self.assertEqual(self.capture.source, "pulse:fixture")
        self.assertEqual(state["paragraphs"][0]["texts"], {"vi": "vi 2000 final", "en": "en(vi 2000 final)"})
        self.assertEqual(self.model.translations, [("vi 2000 final", "vi", "en")])
        logged_text = {event["text"] for event in self.events(state) if "text" in event}
        self.assertEqual(logged_text, {"vi 2000 draft-10", "vi 2000 final", "en(vi 2000 final)"})

    def test_capture_error_keeps_completed_text_and_next_meeting_uses_the_new_source(self):
        first = self.start()
        self.capture.send((1000, 3), (0, 6))
        self.capture.close(RuntimeError("Fixture input disconnected"))
        failed = self.terminal()
        self.assertEqual(failed["state"], "error")
        self.assertIn("Fixture input disconnected", failed["detail"])
        self.assertIn("error", [event["event"] for event in self.events(failed)])
        self.assertEqual(len(failed["paragraphs"]), 1)
        self.assertTrue(failed["export"])
        self.assertIsNone(failed["draft"])

        recovered = self.start(source="clip:vi")
        self.assertNotEqual(first["run"], recovered["run"])
        self.assertEqual(recovered["source"], "clip:vi")
        self.assertEqual(recovered["paragraphs"], [])
        self.assertIsNone(recovered["export"])
        self.capture.close()
        state = self.terminal()
        self.assertEqual(state["state"], "finished")
        self.assertEqual(self.capture.source, "clip:vi")
        self.assertIsNone(state["export"])
