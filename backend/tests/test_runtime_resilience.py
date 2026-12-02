"""Runtime checks using synchronized capture and model substitutes."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest

from backend.app.captions import FRAME_SAMPLES, Options
from backend.app.meeting import MAX_QUEUED_FINALS, Meeting

SPEECH = b"\x00\x08" * FRAME_SAMPLES
SILENCE = b"\x00\x00" * FRAME_SAMPLES
LIVE = Options(("it", "vi"), ("it", "en", "vi"), None, "live")
WAIT = 5


def wait(event):
    if not event.wait(WAIT):
        raise AssertionError("Timed out waiting for the test pipeline")


class RuntimeResilienceTest(unittest.TestCase):
    def start(self, frames, models, *, debug=False):
        work = Path(__file__).resolve().parents[2] / ".scratch"
        directory = Path(self.enterContext(TemporaryDirectory(dir=work))) / "meetings"
        meeting = Meeting(directory, frame_source=frames, model_factory=lambda: models)
        meeting.start("test", LIVE, device="cpu", debug=debug)
        return meeting

    def until(self, meeting, predicate):
        deadline = monotonic() + WAIT
        state = meeting.snapshot()
        while not predicate(state) and monotonic() < deadline:
            state = meeting.snapshot(state["revision"], max(0, deadline - monotonic()))
        self.assertTrue(predicate(state), state)
        return state

    def complete(self, meeting):
        return self.until(meeting, lambda state: state["state"] in ("finished", "error"))

    def events(self, meeting, state):
        path = meeting.directory / state["run"] / "events.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]

    def transcript(self, meeting, state):
        self.assertIsNotNone(state["export"])
        return (meeting.directory.parent / state["export"]).read_text(encoding="utf8")

    def test_final_source_and_english_publish_before_the_next_translation(self):
        english_started, release_english = Event(), Event()
        side_started, release_side = Event(), Event()
        self.addCleanup(release_english.set)
        self.addCleanup(release_side.set)

        class Models:
            def recognize(self, chunk, options, previous):
                return "it", "italiano", {"it": 0.9, "vi": 0.1}, "highest score"

            def translate(self, text, source, target):
                if target == "en":
                    english_started.set()
                    wait(release_english)
                    return "English"
                side_started.set()
                wait(release_side)
                return "tiếng Việt"

        meeting = self.start(lambda source, stop: iter((SPEECH,)), Models(), debug=True)
        wait(english_started)
        source = meeting.snapshot()
        self.assertEqual(source["paragraphs"], [{"lang": "it", "start": 0.0, "texts": {"it": "italiano"}}])
        release_english.set()
        wait(side_started)
        english = meeting.snapshot()
        self.assertEqual(english["paragraphs"][0]["texts"], {"it": "italiano", "en": "English"})
        release_side.set()
        end = self.complete(meeting)
        self.assertEqual(end["state"], "finished")
        self.assertEqual(end["paragraphs"][0]["texts"], {"it": "italiano", "en": "English", "vi": "tiếng Việt"})
        events = self.events(meeting, end)
        capture = next(event for event in events if event["event"] == "capture_start")
        publications = [event for event in events if "presented" in event]
        self.assertEqual([event["text"] for event in publications], ["italiano", "English", "tiếng Việt"])
        self.assertEqual([event["revision"] for event in publications[:2]], [source["revision"], english["revision"]])
        for event in publications:
            self.assertEqual((event["start"], event["end"], event["language"], event["final"]), (0.0, 0.1, "it", True))
            self.assertGreaterEqual(event["presented"], capture["elapsed"])
        self.assertEqual(publications[0]["reason"], "highest score")
        self.assertEqual(sorted(event["presented"] for event in publications), [event["presented"] for event in publications])

    def test_translation_failure_retains_final_text_and_joins_capture(self):
        for failing_target in ("en", "vi"):
            with self.subTest(failing_target=failing_target):
                calls = []
                capture_closed = Event()

                def frames(source, stop):
                    calls.append(source)
                    try:
                        yield SPEECH
                        yield from [SILENCE] * 6
                        yield SPEECH
                        yield from [SILENCE] * 6
                        wait(stop)
                    finally:
                        capture_closed.set()

                class Models:
                    def recognize(self, chunk, options, previous):
                        return "it", "Primo" if chunk.start == 0 else "Secondo", {}, "test language"

                    def translate(self, text, source, target):
                        if target == failing_target and text.startswith("Secondo"):
                            raise RuntimeError("Translation failed")
                        return f"{text} {target}"

                meeting = self.start(frames, Models())
                end = self.complete(meeting)
                self.assertEqual((end["state"], end["detail"]), ("error", "Translation failed"))
                self.assertTrue(capture_closed.is_set())
                self.assertEqual(calls, ["test"])
                english = "Primo en" + (" Secondo en" if failing_target == "vi" else "")
                expected = {"it": "Primo Secondo", "en": english, "vi": "Primo en vi"}
                self.assertEqual(end["paragraphs"], [{"lang": "it", "start": 0.0, "texts": expected}])
                transcript = self.transcript(meeting, end)
                for line in expected.values():
                    self.assertIn(f"\n{line}\n", transcript)
                events = self.events(meeting, end)
                self.assertEqual(sum(event["event"] == "capture_start" for event in events), 1)
                self.assertEqual([event["event"] for event in events[-2:]], ["error", "stop"])
                self.assertFalse(any("text" in event for event in events))

    def test_latest_queued_draft_uses_current_configuration_and_stop_drains_final(self):
        final_started, release_final = Event(), Event()
        drafts_queued, draft_translation_started = Event(), Event()
        release_draft_translation = Event()
        self.addCleanup(release_final.set)
        self.addCleanup(release_draft_translation.set)
        recognitions = []

        def frames(source, stop):
            yield SPEECH
            yield from [SILENCE] * 6
            wait(final_started)
            yield from [SPEECH] * 30
            drafts_queued.set()
            wait(stop)

        class Models:
            def recognize(self, chunk, options, previous):
                seconds = len(chunk.pcm) // (FRAME_SAMPLES * 20)
                recognitions.append((chunk.final, seconds, options.lock))
                if chunk.start == 0:
                    final_started.set()
                    wait(release_final)
                language = options.lock or "it"
                return language, f"{language} {seconds}", {}, "test language"

            def translate(self, text, source, target):
                if text == "it 3":
                    draft_translation_started.set()
                    wait(release_draft_translation)
                return f"{text} {target}"

        meeting = self.start(frames, Models())
        wait(drafts_queued)
        release_final.set()
        wait(draft_translation_started)
        state = meeting.snapshot()
        self.assertEqual(state["draft"]["texts"], {"it": "it 3"})
        configured = Options(("it", "vi"), ("en", "vi"), "vi", "hybrid")
        meeting.configure(configured, state["run"])
        release_draft_translation.set()
        state = self.until(meeting, lambda state: (state["draft"] or {}).get("lang") == "vi")
        self.assertEqual(state["draft"]["texts"], {"vi": "vi 3"})
        meeting.stop(state["run"])
        end = self.complete(meeting)
        self.assertEqual(end["state"], "finished")
        self.assertIsNone(end["draft"])
        self.assertEqual(recognitions, [(True, 0, None), (False, 3, None), (False, 3, "vi"), (True, 3, "vi")])
        self.assertEqual([p["lang"] for p in end["paragraphs"]], ["it", "vi"])
        self.assertEqual(end["paragraphs"][1]["texts"], {"vi": "vi 3", "en": "vi 3 en"})
        events = self.events(meeting, end)
        changes = [event for event in events if event["event"] == "configure"]
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]["previous"]["mode"], "live")
        self.assertEqual(changes[0]["options"], {"allowed": ["it", "vi"], "panes": ["en", "vi"], "lock": "vi", "mode": "hybrid"})
        stale = [event for event in events if event["event"] == "translation" and not event["final"]]
        self.assertEqual(len(stale), 1)
        self.assertNotIn("presented", stale[0])
        self.assertLessEqual(changes[0]["elapsed"], stale[0]["elapsed"])

    def test_backpressure_finishes_all_admitted_finals_in_order(self):
        first_final_started, release_first_final, capture_closed = Event(), Event(), Event()
        self.addCleanup(release_first_final.set)
        captured = []
        recognized = []

        def frames(source, stop):
            try:
                for index in range(MAX_QUEUED_FINALS * 2):
                    captured.append(index)
                    yield SPEECH
                    yield from [SILENCE] * 6
                    if not index:
                        wait(first_final_started)
            finally:
                capture_closed.set()

        class Models:
            def recognize(self, chunk, options, previous):
                recognized.append(chunk.start)
                if chunk.start == 0:
                    first_final_started.set()
                    wait(release_first_final)
                return "it", str(chunk.start), {}, "test language"

            def translate(self, text, source, target):
                return text

        meeting = self.start(frames, Models())
        wait(capture_closed)
        release_first_final.set()
        end = self.complete(meeting)
        self.assertEqual(end["state"], "error")
        self.assertIn("Inference fell behind capture", end["detail"])
        self.assertEqual(captured, list(range(MAX_QUEUED_FINALS + 1)))
        self.assertEqual(recognized, [index * 7 * FRAME_SAMPLES for index in captured])
        combined = " ".join(map(str, recognized))
        self.assertEqual(end["paragraphs"][0]["texts"], {"it": combined, "en": combined, "vi": combined})


if __name__ == "__main__":
    unittest.main()
