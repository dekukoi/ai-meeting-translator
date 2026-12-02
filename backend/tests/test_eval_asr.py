import csv
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

import eval_asr


ROOT = Path(__file__).resolve().parents[2]
ITALIAN = ("italian_audio.mp3", "native-italian.txt")
VIETNAMESE = ("native-vietnamse.mp3", "native-vietnamse")
ACCENTED_ENGLISH = ("english-with-vietnamese-accent.mp3", "english-with-vietnamese-accent")


class AsrEvaluationTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.samples = Path(temporary.name)
        self.output = self.samples / "runs"
        self.responses = {}

    def write_sample(self, clip, reference, *, errors, punctuated, terms, unrestricted, scores):
        expected_words = [f"word{index}" for index in range(20)]
        (self.samples / reference).write_text(" ".join(expected_words), encoding="utf-8")
        if terms is not None:
            (self.samples / clip).with_suffix(".terms.txt").write_text(
                "".join(f"{expected_words[index]}\n" for index in terms), encoding="utf-8",
            )
        observed_words = expected_words[:20 - errors] + ["substitute"] * errors
        segments = []
        for index in range(10):
            text = " ".join(observed_words[index * 2:index * 2 + 2])
            if index < punctuated:
                text += "."
            segments.append(SimpleNamespace(text=text, start=index, end=index + 1))
        self.responses[clip] = (unrestricted, scores, segments)

    def run_evaluator(self):
        class WhisperModel:
            def __init__(model, *args, **kwargs):
                pass

            def detect_language(model, *, audio):
                unrestricted, scores, _ = self.responses[audio[0]]
                return unrestricted, scores[unrestricted], list(scores.items())

            def transcribe(model, audio, **kwargs):
                return iter(self.responses[audio[0]][2]), None

        whisper = ModuleType("faster_whisper")
        whisper.WhisperModel = WhisperModel
        audio = ModuleType("faster_whisper.audio")
        audio.decode_audio = lambda path: [Path(path).name] * 160000
        args = ["eval_asr.py", str(self.samples), "--device", "cpu", "--output", str(self.output)]
        output, errors = StringIO(), StringIO()
        with patch.dict(sys.modules, {"faster_whisper": whisper, "faster_whisper.audio": audio}), \
                patch.object(sys, "argv", args), redirect_stdout(output), redirect_stderr(errors):
            status = eval_asr.main()
        run = next(self.output.iterdir())
        return status, output.getvalue(), errors.getvalue(), run

    def test_cli_reports_inclusive_bars_and_misses_for_each_clip(self):
        self.write_sample(*ITALIAN, errors=4, punctuated=9, terms=[0, 1, 2, 3, 19],
                          unrestricted="en", scores={"en": .6, "it": .3, "vi": .1})
        self.write_sample(*VIETNAMESE, errors=5, punctuated=8, terms=[0, 1, 2, 18, 19],
                          unrestricted="en", scores={"en": .6, "it": .3, "vi": .1})
        self.write_sample(*ACCENTED_ENGLISH, errors=3, punctuated=9, terms=[0, 1, 2, 3, 19],
                          unrestricted="it", scores={"it": .6, "en": .3, "vi": .1})

        status, output, errors, run = self.run_evaluator()

        self.assertEqual(status, 0, errors)
        self.assertIn(
            "italian_audio.mp3\n"
            "  WER 20.0% (pass, <= 20%)\n"
            "  Terminal punctuation 90.0% (pass, >= 90%)\n"
            "  Domain-term recall 80.0% (pass, >= 80%)\n"
            "  Restricted language it (pass, expected it)\n"
            "  10 s window ",
            output,
        )
        self.assertIn(
            "native-vietnamse.mp3\n"
            "  WER 25.0% (miss, <= 20%)\n"
            "  Terminal punctuation 80.0% (miss, >= 90%)\n"
            "  Domain-term recall 60.0% (miss, >= 80%)\n"
            "  Restricted language it (miss, expected vi)\n"
            "  10 s window ",
            output,
        )
        self.assertIn(
            "english-with-vietnamese-accent.mp3\n"
            "  WER 15.0% (pass, <= 15%)\n"
            "  Terminal punctuation 90.0% (pass, >= 90%)\n"
            "  Domain-term recall 80.0% (pass, >= 80%)\n"
            "  Restricted language en (pass, expected en)\n"
            "  10 s window ",
            output,
        )
        with (run / "results.csv").open(encoding="utf-8", newline="") as results:
            reader = csv.DictReader(results)
            self.assertEqual(reader.fieldnames, [
                "clip", "expected", "unrestricted", "selected", "language_correct", "wer",
                "terminal_punctuation_rate", "term_recall", "audio_seconds", "recognition_seconds",
                "real_time_factor", "window_10s_seconds", "gpu_memory_used_mib",
            ])
            self.assertEqual([row["term_recall"] for row in reader], ["0.8", "0.6", "0.8"])
        events = [json.loads(line) for line in (run / "events.jsonl").read_text().splitlines()]
        self.assertEqual(events[-1]["event"], "complete")

    def test_cli_reports_missing_and_empty_lists_as_unmeasured(self):
        self.write_sample(*ITALIAN, errors=0, punctuated=10, terms=None,
                          unrestricted="it", scores={"it": .9, "vi": .1})
        self.write_sample(*VIETNAMESE, errors=0, punctuated=10, terms=[],
                          unrestricted="vi", scores={"vi": .9, "it": .1})
        self.write_sample(*ACCENTED_ENGLISH, errors=4, punctuated=10, terms=[0],
                          unrestricted="en", scores={"en": .9, "vi": .1})

        status, output, errors, run = self.run_evaluator()

        self.assertEqual(status, 0, errors)
        self.assertEqual(output.count("Domain-term recall unmeasured (>= 80%)"), 2)
        self.assertIn("WER 20.0% (miss, <= 15%)", output)
        with (run / "results.csv").open(encoding="utf-8", newline="") as results:
            self.assertEqual([row["term_recall"] for row in csv.DictReader(results)], ["", "", "1.0"])

    def test_cli_reports_execution_errors_with_failure_status(self):
        status, _, errors, run = self.run_evaluator()

        self.assertEqual(status, 1)
        self.assertIn("Evaluation stopped:", errors)
        events = [json.loads(line) for line in (run / "events.jsonl").read_text().splitlines()]
        self.assertEqual(events[-1]["event"], "error")

    def test_bundled_lists_use_verbatim_phrases_from_their_references(self):
        samples = ROOT / "ai-translator-sample-audio"
        for _, clip, reference, _ in eval_asr.SAMPLES:
            with self.subTest(clip=clip):
                reference_text = (samples / reference).read_text(encoding="utf-8-sig")
                terms_path = (samples / clip).with_suffix(".terms.txt")
                terms = terms_path.read_text(encoding="utf-8-sig").splitlines()
                self.assertTrue(terms)
                self.assertEqual(len(terms), len(set(terms)))
                for term in terms:
                    self.assertRegex(term, r"[^\W_]")
                    self.assertRegex(reference_text, rf"(?<![^\W_]){re.escape(term)}(?![^\W_])")


if __name__ == "__main__":
    unittest.main()
