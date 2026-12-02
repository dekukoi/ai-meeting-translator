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


def read_events(run):
    return [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]


class AsrEvaluationTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.samples = Path(temporary.name)
        self.output = self.samples / "runs"
        self.responses = {}

    def write_sample(self, clip, reference, *, errors, punctuated, terms, unrestricted, scores, word_count=20):
        expected_words = [f"word{index}" for index in range(word_count)]
        (self.samples / reference).write_text(" ".join(expected_words), encoding="utf-8")
        if terms is not None:
            (self.samples / clip).with_suffix(".terms.txt").write_text(
                "".join(f"{expected_words[index]}\n" for index in terms), encoding="utf-8",
            )
        observed_words = expected_words[:word_count - errors] + ["substitute"] * errors
        segments = []
        for index in range(10):
            start = index * word_count // 10
            end = (index + 1) * word_count // 10
            text = " ".join(observed_words[start:end])
            if index < punctuated:
                text += "."
            segments.append(SimpleNamespace(text=text, start=index, end=index + 1))
        self.responses[clip] = (unrestricted, scores, segments)

    def write_timing_samples(self):
        for sample, language, other in ((ITALIAN, "it", "vi"), (VIETNAMESE, "vi", "it"),
                                        (ACCENTED_ENGLISH, "en", "vi")):
            self.write_sample(*sample, errors=0, punctuated=10, terms=None,
                              unrestricted=language, scores={language: .9, other: .1})

    def run_evaluator(self, *, window_times=(0.5, 0.5, 0.5), audio_samples=160000, device="cpu"):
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
        audio.decode_audio = lambda path: [Path(path).name] * audio_samples
        args = ["eval_asr.py", str(self.samples), "--device", device, "--output", str(self.output)]
        output, errors = StringIO(), StringIO()
        readings = [reading for window_time in window_times for reading in (0.0, 2.0, 0.0, window_time)]
        with patch.dict(sys.modules, {"faster_whisper": whisper, "faster_whisper.audio": audio}), \
                patch.object(eval_asr, "perf_counter", side_effect=readings), \
                patch.object(eval_asr.subprocess, "run", return_value=SimpleNamespace(stdout="256\n")), \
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
        self.assertTrue(output.endswith(
            "Overall ASR quality: miss\n"
            "  native-vietnamse.mp3: WER (miss)\n"
            "  native-vietnamse.mp3: Terminal punctuation (miss)\n"
            "  native-vietnamse.mp3: Domain-term recall (miss)\n"
            "  native-vietnamse.mp3: Restricted language (miss)\n"
        ), output)
        with (run / "results.csv").open(encoding="utf-8", newline="") as results:
            reader = csv.DictReader(results)
            self.assertEqual(reader.fieldnames, [
                "clip", "expected", "unrestricted", "selected", "language_correct", "wer",
                "terminal_punctuation_rate", "term_recall", "audio_seconds", "recognition_seconds",
                "real_time_factor", "window_10s_seconds", "gpu_memory_used_mib",
            ])
            self.assertEqual([row["term_recall"] for row in reader], ["0.8", "0.6", "0.8"])
        events = read_events(run)
        self.assertEqual(events[-1]["event"], "complete")

    def test_cli_overall_miss_when_only_one_quality_criterion_misses(self):
        self.write_sample(*ITALIAN, errors=0, punctuated=10, terms=[0],
                          unrestricted="it", scores={"it": .9, "vi": .1})
        self.write_sample(*ACCENTED_ENGLISH, errors=0, punctuated=10, terms=[0],
                          unrestricted="en", scores={"en": .9, "vi": .1})
        passing_vietnamese = dict(errors=0, punctuated=10, terms=[0],
                                  unrestricted="vi", scores={"vi": .9, "it": .1})
        cases = (
            ("WER", {"errors": 5}),
            ("Terminal punctuation", {"punctuated": 8}),
            ("Domain-term recall", {"errors": 1, "terms": [19]}),
            ("Restricted language", {"unrestricted": "it", "scores": {"it": .9, "vi": .1}}),
        )
        for index, (criterion, overrides) in enumerate(cases):
            with self.subTest(criterion=criterion):
                self.output = self.samples / f"runs-{index}"
                self.write_sample(*VIETNAMESE, **(passing_vietnamese | overrides))

                status, output, errors, _ = self.run_evaluator()

                self.assertEqual(status, 0, errors)
                self.assertTrue(output.endswith(
                    f"Overall ASR quality: miss\n  {VIETNAMESE[0]}: {criterion} (miss)\n"
                ), output)

    def test_cli_overall_miss_includes_missing_lists_and_a_wer_miss_rounded_to_the_bar(self):
        self.write_sample(*ITALIAN, errors=0, punctuated=10, terms=None,
                          unrestricted="it", scores={"it": .9, "vi": .1})
        self.write_sample(*VIETNAMESE, errors=0, punctuated=10, terms=[],
                          unrestricted="vi", scores={"vi": .9, "it": .1})
        self.write_sample(*ACCENTED_ENGLISH, errors=20, punctuated=10, terms=[0],
                          unrestricted="en", scores={"en": .9, "vi": .1}, word_count=133)

        status, output, errors, run = self.run_evaluator()

        self.assertEqual(status, 0, errors)
        self.assertEqual(output.count("Domain-term recall unmeasured (>= 80%)"), 2)
        self.assertIn("WER 15.0% (miss, <= 15%)", output)
        self.assertTrue(output.endswith(
            "Overall ASR quality: miss\n"
            "  italian_audio.mp3: Domain-term recall (unmeasured)\n"
            "  native-vietnamse.mp3: Domain-term recall (unmeasured)\n"
            "  english-with-vietnamese-accent.mp3: WER (miss)\n"
        ), output)
        with (run / "results.csv").open(encoding="utf-8", newline="") as results:
            self.assertEqual([row["term_recall"] for row in csv.DictReader(results)], ["", "", "1.0"])

    def test_cli_overall_unmeasured_when_remaining_quality_checks_pass(self):
        self.write_timing_samples()
        self.write_sample(*ITALIAN, errors=0, punctuated=10, terms=[0],
                          unrestricted="it", scores={"it": .9, "vi": .1})

        status, output, errors, _ = self.run_evaluator()

        self.assertEqual(status, 0, errors)
        self.assertTrue(output.endswith(
            "Overall ASR quality: unmeasured\n"
            "  native-vietnamse.mp3: Domain-term recall (unmeasured)\n"
            "  english-with-vietnamese-accent.mp3: Domain-term recall (unmeasured)\n"
        ), output)

    def test_cli_overall_pass_after_all_clips_despite_slow_window(self):
        for sample, language, other, errors in ((ITALIAN, "it", "vi", 4), (VIETNAMESE, "vi", "it", 4),
                                                (ACCENTED_ENGLISH, "en", "vi", 3)):
            self.write_sample(*sample, errors=errors, punctuated=9, terms=[0, 1, 2, 3, 19],
                              unrestricted=language, scores={language: .9, other: .1})

        status, output, errors, _ = self.run_evaluator(window_times=(0.5, 0.8, 1.5))

        self.assertEqual(status, 0, errors)
        self.assertEqual(output.count("Overall ASR quality:"), 1)
        self.assertTrue(output.endswith(
            "  10 s window 1.50 s (over 1.0 s). Consider planning for Hybrid mode.\n"
            "Overall ASR quality: pass\n"
        ), output)

    def test_cli_reports_execution_errors_after_a_clip_without_an_overall_verdict(self):
        self.write_sample(*ITALIAN, errors=0, punctuated=10, terms=[0],
                          unrestricted="it", scores={"it": .9, "vi": .1})

        status, output, errors, run = self.run_evaluator()

        self.assertEqual(status, 1)
        self.assertIn("Evaluation stopped:", errors)
        self.assertNotIn("Overall ASR quality:", output)
        with (run / "results.csv").open(encoding="utf-8", newline="") as results:
            self.assertEqual([row["clip"] for row in csv.DictReader(results)], [ITALIAN[0]])
        events = read_events(run)
        self.assertEqual([event["event"] for event in events if event["event"] != "segment"],
                         ["start", "input", "language_choice", "result", "error"])
        self.assertEqual(events[-1]["clip"], VIETNAMESE[0])

    def test_cli_reports_window_verdicts_from_unrounded_recognition_times(self):
        self.write_timing_samples()

        cases = (
            ((0.7, 1.0, 1.0001), (
                "0.70 s (meets benchmark, <= 0.7 s)",
                "1.00 s (above target, > 0.7 s and <= 1.0 s). Measure live captions on the meeting laptop.",
                "1.00 s (over 1.0 s). Consider planning for Hybrid mode.",
            )),
            ((0.6999, 0.7001, 0.85), (
                "0.70 s (meets benchmark, <= 0.7 s)",
                "0.70 s (above target, > 0.7 s and <= 1.0 s). Measure live captions on the meeting laptop.",
                "0.85 s (above target, > 0.7 s and <= 1.0 s). Measure live captions on the meeting laptop.",
            )),
        )
        for window_times, verdicts in cases:
            with self.subTest(window_times=window_times):
                self.output = self.samples / f"runs-{window_times[0]}"
                status, output, errors, run = self.run_evaluator(window_times=window_times)

                self.assertEqual(status, 0, errors)
                self.assertEqual(re.findall(r"^(\S+\.mp3)\n(?:  .*\n)*  10 s window (.+)$", output, re.M),
                                 list(zip((ITALIAN[0], VIETNAMESE[0], ACCENTED_ENGLISH[0]), verdicts)))
                with (run / "results.csv").open(encoding="utf-8", newline="") as results:
                    self.assertEqual([float(row["window_10s_seconds"]) for row in csv.DictReader(results)],
                                     list(window_times))
                events = read_events(run)
                self.assertEqual([event["window_10s_seconds"] for event in events if event["event"] == "result"],
                                 list(window_times))

    def test_cli_identifies_device_and_explains_how_to_measure_live_caption_delay(self):
        self.write_timing_samples()
        gpu_reminder = "Measure GPU timing separately on the meeting laptop."
        for device, label, gpu_memory in (("cpu", "CPU", ""), ("cuda", "CUDA GPU", "256")):
            with self.subTest(device=device):
                self.output = self.samples / f"runs-{device}"
                status, output, errors, run = self.run_evaluator(device=device)

                self.assertEqual(status, 0, errors)
                self.assertIn(f"The 10 s window benchmark measures ASR time on the {label}.", output)
                self.assertIn("Measure end-to-end delay from speech to the first correct visible English caption "
                              "during a live call on the meeting laptop.", output)
                self.assertEqual(gpu_reminder in output, device == "cpu")
                with (run / "results.csv").open(encoding="utf-8", newline="") as results:
                    self.assertEqual([row["gpu_memory_used_mib"] for row in csv.DictReader(results)], [gpu_memory] * 3)

    def test_cli_requires_a_full_ten_second_recording_for_timing(self):
        self.write_sample(*ITALIAN, errors=0, punctuated=10, terms=None,
                          unrestricted="it", scores={"it": .9, "vi": .1})

        status, output, errors, run = self.run_evaluator(audio_samples=159999)

        self.assertEqual(status, 1)
        self.assertIn("Evaluation stopped: italian_audio.mp3 needs at least 10 seconds for the window benchmark", errors)
        self.assertNotIn("  10 s window", output)
        self.assertEqual((run / "results.csv").read_text(encoding="utf-8"), "")
        events = read_events(run)
        self.assertEqual([event["event"] for event in events], ["start", "input", "error"])
        self.assertEqual(events[-1]["clip"], ITALIAN[0])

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
