import csv
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import wave


ROOT = Path(__file__).resolve().parents[2]


class CaptionReviewTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=ROOT / "backend" / "tests")
        self.addCleanup(temp.cleanup)
        directory = Path(temp.name)
        self.events = directory / "events.jsonl"
        self.audio = directory / "capture.wav"
        self.worksheet = directory / "caption-review.csv"
        self.revisions = directory / "english-revisions.txt"
        with wave.open(str(self.audio), "wb") as audio:
            audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            audio.writeframes(bytes(8000 * 2 * 20))
        self.records = [
            dict(event="start", elapsed=0, run="test-run", debug=True, source="pulse:input",
                 models="whisper/nllb", options={"mode": "live"}),
            dict(event="capture_start", elapsed=20),
            dict(event="recognition", language="it", presented=24, revision=4,
                 start=1, end=3, final=False, text="Giovedì"),
            dict(event="translation", elapsed=25, target="en", start=1, end=3, final=False,
                 text="Unpublished translation"),
            dict(event="translation", presented=26, elapsed=27, revision=6, target="en",
                 start=1, end=5, final=False, text="Thursday"),
            dict(event="translation", presented=34, revision=7, target="en", start=1, end=10,
                 final=True, text="Thursday, the 24th"),
            dict(event="recognition", language="en", presented=35, revision=10,
                 start=12, end=14, final=False, text="Don't order 24 boxes."),
            dict(event="stop", elapsed=40, paragraphs=2),
        ]

    def write_events(self):
        self.events.write_text("".join(json.dumps(event) + "\n" for event in self.records), encoding="utf-8")

    def run_review(self, action, audio=True):
        args = [sys.executable, "-B", "-m", "backend.review_captions", action, str(self.events)]
        if audio:
            args.extend(("--audio", str(self.audio)))
        return subprocess.run(args, capture_output=True, text=True, cwd=ROOT, timeout=10)

    def complete_review(self, revisions="6", **first_row):
        with self.worksheet.open(encoding="utf-8", newline="") as source:
            reader = csv.DictReader(source)
            fields = reader.fieldnames
            rows = list(reader)
        for index, row in enumerate(rows):
            row.update(sentence=f"Sentence {index + 1}", detail=f"Detail {index + 1}",
                       audio_offset_s=str(1 + index / 4), first_correct_revision=revisions,
                       meaning="no" if index < 2 else "yes", numbers="yes", dates="n/a", negations="yes")
        rows[0].update(first_row)
        with self.worksheet.open("w", encoding="utf-8", newline="") as target:
            writer = csv.DictWriter(target, fields)
            writer.writeheader()
            writer.writerows(rows)

    def test_uses_published_english_and_flags_on_screen_latency_as_unverified(self):
        self.write_events()
        prepare = self.run_review("prepare")
        self.assertEqual(prepare.returncode, 0, prepare.stdout + prepare.stderr)
        notes = self.revisions.read_text(encoding="utf-8")
        self.assertIn("Revision 6 (draft)  capture 1.000–5.000 s  published +6.000 s", notes)
        self.assertIn("Revision 7 (final)", notes)
        self.assertIn("Revision 10 (draft)", notes)
        self.assertNotIn("Giovedì", notes)
        self.assertNotIn("Unpublished translation", notes)
        incomplete = self.run_review("score")
        self.assertEqual(incomplete.returncode, 2)
        self.assertIn("Unfinished review", incomplete.stdout)

        self.complete_review()
        self.assertEqual(self.run_review("prepare").returncode, 0)
        result = self.run_review("score")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Meaning preserved: 8/10", result.stdout)
        self.assertIn("Numbers, dates and negations intact: 10/10", result.stdout)
        self.assertIn("Server publication within 5 s: 10/10", result.stdout)
        self.assertIn("On-screen delay: unverified", result.stdout)
        self.assertNotIn("Review passed", result.stdout)

    def test_late_or_never_conveyed_detail_and_corrupted_facts_fail(self):
        self.write_events()
        self.assertEqual(self.run_review("prepare").returncode, 0)
        for revision, message in (("7", "13.000 s"), ("never", "never conveyed")):
            with self.subTest(revision=revision):
                self.complete_review(first_correct_revision=revision, dates="no")
                result = self.run_review("score")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(f"Sample 1 delay: {message}", result.stdout)
                self.assertIn("Numbers, dates and negations intact: 9/10", result.stdout)
                self.assertIn("Server publication within 5 s: 9/10", result.stdout)

    def test_later_correct_revision_observed_on_one_page_can_verify_gate(self):
        self.records[5].update(presented=25.9)
        self.records[4].update(presented=25.8)
        self.records.insert(-1, dict(event="browser_observation", elapsed=26, revision=7, page="page-a"))
        self.records.append(dict(event="browser_observation", elapsed=41, revision=7, page="page-a"))
        self.write_events()
        prepared = self.run_review("prepare")
        self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
        notes = self.revisions.read_text(encoding="utf-8")
        self.assertIn("page-a: receipt +6.000 s", notes)
        self.assertNotIn("+21.000 s", notes)
        self.complete_review(revisions="6, 7")

        result = self.run_review("score")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Sample 1 delay: 4.800 s", result.stdout)
        self.assertIn("Sample 1 observed upper bound: 5.000 s (revision 7)", result.stdout)
        self.assertIn("On-screen delay: within 5 s for all 10 samples on page page-a", result.stdout)

    def test_partial_pages_and_late_receipt_leave_on_screen_gate_unverified(self):
        self.records[1].update(elapsed=20.0003)
        self.records[4].update(presented=25.8)
        self.records[5].update(presented=25.9)
        self.records[-1:-1] = [
            dict(event="browser_observation", elapsed=26.0003, revision=7, page="page-a"),
            dict(event="browser_observation", elapsed=26.0004, revision=6, page="page-b"),
        ]
        self.write_events()
        self.assertEqual(self.run_review("prepare").returncode, 0)
        self.complete_review(first_correct_revision="6, 7")

        result = self.run_review("score")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Server publication within 5 s: 10/10 judged", result.stdout)
        self.assertIn("Browser page page-a", result.stdout)
        self.assertIn("Observed upper bounds within 5 s: 1/10 (1/10 have receipts)", result.stdout)
        self.assertIn("Browser page page-b", result.stdout)
        self.assertIn("Sample 1 observed upper bound: 5.001 s (revision 6)", result.stdout)
        self.assertIn("Observed upper bounds within 5 s: 9/10 (10/10 have receipts)", result.stdout)
        self.assertIn("On-screen delay: unverified", result.stdout)
        self.assertIn("Late receipts do not establish when the caption first appeared", result.stdout)

    def test_late_observation_is_accepted_after_stop(self):
        self.records.append(dict(event="browser_observation", elapsed=41, revision=6, page="page-a"))
        self.write_events()
        self.assertEqual(self.run_review("prepare").returncode, 0)
        self.complete_review()

        result = self.run_review("score")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Sample 1 observed upper bound: 20.000 s (revision 6)", result.stdout)
        self.assertIn("On-screen delay: unverified", result.stdout)

    def test_invalid_annotations_are_rejected(self):
        self.write_events()
        self.assertEqual(self.run_review("prepare").returncode, 0)
        for fields in ({"first_correct_revision": "4"}, {"audio_offset_s": "NaN"},
                       {"audio_offset_s": "12"}, {"negations": "maybe"}, {"run": "another-run"}):
            with self.subTest(fields=fields):
                self.complete_review(**fields)
                result = self.run_review("score")
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("Review unavailable", result.stdout)
                self.assertNotIn("Review passed", result.stdout)

    def test_missing_audio_debug_text_and_demo_block_results(self):
        self.write_events()
        self.assertEqual(self.run_review("prepare").returncode, 0)
        self.complete_review()
        result = self.run_review("score", audio=False)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("Missing or unreadable matching source audio", result.stdout)

        self.records[0].update(source="demo", models="scripted", debug=False)
        del self.records[4]["text"]
        self.records.pop()
        self.write_events()
        result = self.run_review("score")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("Missing debug text", result.stdout)
        self.assertIn("scripted captions", result.stdout)
        self.assertIn("Debug caption logging was disabled", result.stdout)
        self.assertIn("Meeting log is unfinished", result.stdout)
        self.assertNotIn("Review passed", result.stdout)
