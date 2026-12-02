"""Evaluate the three meeting audio samples with faster-whisper."""
import argparse
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
from time import perf_counter
import unicodedata
from uuid import uuid4

from backend.model_setup import check_whisper


SAMPLES = [
    ("it", "italian_audio.mp3", "native-italian.txt", ("it", "vi")),
    ("vi", "native-vietnamse.mp3", "native-vietnamse", ("it", "vi")),
    ("en", "english-with-vietnamese-accent.mp3", "english-with-vietnamese-accent", ("en", "vi")),
]


def words(text):
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFC", text.casefold()))


def word_error_rate(reference, hypothesis):
    expected = words(reference)
    observed = words(hypothesis)
    if not expected:
        raise ValueError("Reference has no words")
    previous = list(range(len(observed) + 1))
    for index, word in enumerate(expected, start=1):
        row = [index]
        for column, guess in enumerate(observed, start=1):
            row.append(min(row[-1] + 1, previous[column] + 1,
                           previous[column - 1] + (word != guess)))
        previous = row
    return previous[-1] / len(expected)


def term_recall(terms_file, hypothesis):
    if not terms_file.exists():
        return None
    terms = [words(line) for line in terms_file.read_text(encoding="utf-8-sig").splitlines()]
    terms = [term for term in terms if term]
    if not terms:
        return None
    normalized = " " + " ".join(words(hypothesis)) + " "
    hits = sum((" " + " ".join(term) + " ") in normalized for term in terms)
    return hits / len(terms)


def gpu_memory_mib():
    """Snapshot of total device memory in use, including other processes."""
    try:
        result = subprocess.run(
            ["nvidia-smi", "-i", "0", "--query-gpu=memory.used",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, check=True, timeout=5,
        )
        return int(result.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def evaluate(model, audio, reference, audio_path, expected, allowed, emit, debug):
    seconds = len(audio) / 16000
    if seconds < 10:
        raise ValueError(f"{audio_path.name} needs at least 10 seconds for the window benchmark")

    start = perf_counter()
    unrestricted, _, probabilities = model.detect_language(audio=audio)
    scores = dict(probabilities)
    selected = max(allowed, key=scores.__getitem__)
    emit("language_choice", clip=audio_path.name, allowed=allowed, unrestricted=unrestricted,
         scores={lang: scores[lang] for lang in allowed}, selected=selected)

    segments, _ = model.transcribe(audio, language=selected, beam_size=1, word_timestamps=True)
    segments = list(segments)
    elapsed = perf_counter() - start
    hypothesis = " ".join(segment.text.strip() for segment in segments)
    for segment in segments:
        detail = {}
        if debug:
            detail = {"text": segment.text, "words": [
                {"word": w.word, "start": w.start, "end": w.end, "probability": w.probability}
                for w in segment.words or []
            ]}
        emit("segment", clip=audio_path.name, start=segment.start, end=segment.end, **detail)

    start = perf_counter()
    window_segments, _ = model.transcribe(audio[:160000], language=selected, beam_size=1,
                                          word_timestamps=True)
    list(window_segments)
    window_seconds = perf_counter() - start
    punctuated = sum(bool(re.search(r"""[.!?…]["'”’»)]*\s*$""", s.text)) for s in segments)
    return {
        "clip": audio_path.name, "expected": expected, "unrestricted": unrestricted,
        "selected": selected, "language_correct": selected == expected,
        "wer": word_error_rate(reference, hypothesis),
        "terminal_punctuation_rate": punctuated / len(segments) if segments else 0.0,
        "term_recall": term_recall(audio_path.with_suffix(".terms.txt"), hypothesis),
        "audio_seconds": seconds, "recognition_seconds": elapsed, "real_time_factor": elapsed / seconds,
        "window_10s_seconds": window_seconds,
    }


def rate_check(rate, threshold, *, minimum):
    bar = f"{'>=' if minimum else '<='} {threshold:.0%}"
    if rate is None:
        return f"unmeasured ({bar})", "unmeasured"
    meets_bar = rate >= threshold if minimum else rate <= threshold
    verdict = "pass" if meets_bar else "miss"
    return f"{rate:.1%} ({verdict}, {bar})", verdict


def quality_checks(row):
    wer_bar = 0.15 if row["expected"] == "en" else 0.20
    language_verdict = "pass" if row["language_correct"] else "miss"
    return (
        ("WER", *rate_check(row["wer"], wer_bar, minimum=False)),
        ("Terminal punctuation", *rate_check(row["terminal_punctuation_rate"], 0.90, minimum=True)),
        ("Domain-term recall", *rate_check(row["term_recall"], 0.80, minimum=True)),
        ("Restricted language", f"{row['selected']} ({language_verdict}, expected {row['expected']})",
         language_verdict),
    )


def print_quality_report(row, checks):
    window_seconds = row["window_10s_seconds"]
    target_seconds = 0.7
    hybrid_threshold_seconds = 1.0
    if window_seconds <= target_seconds:
        window_verdict = f"(meets benchmark, <= {target_seconds} s)"
    elif window_seconds <= hybrid_threshold_seconds:
        window_verdict = (
            f"(above target, > {target_seconds} s and <= {hybrid_threshold_seconds} s). "
            "Measure live captions on the meeting laptop."
        )
    else:
        window_verdict = f"(over {hybrid_threshold_seconds} s). Consider planning for Hybrid mode."
    lines = [row["clip"]]
    lines.extend(f"  {criterion} {detail}" for criterion, detail, _ in checks)
    lines.append(f"  10 s window {window_seconds:.2f} s {window_verdict}")
    print("\n".join(lines))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("samples", type=Path, nargs="?",
                        default=Path(__file__).resolve().parent / "ai-translator-sample-audio")
    parser.add_argument("--model", default="large-v3-turbo")
    parser.add_argument("--local-files-only", action="store_true",
                        help="Require --model to point to a complete local Whisper directory")
    parser.add_argument("--device", choices=("cuda", "cpu"), default="cuda")
    parser.add_argument("--compute-type")
    parser.add_argument("--debug", action="store_true", help="Include recognized words in the run log")
    parser.add_argument("--output", type=Path, default=Path("eval_out"))
    args = parser.parse_args()
    if args.local_files_only:
        directory = Path(args.model).resolve()
        try:
            check_whisper(directory)
        except (OSError, ValueError) as error:
            parser.error(str(error))
        args.model = str(directory)
    compute_type = args.compute_type or ("int8_float16" if args.device == "cuda" else "int8")
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid4().hex[:12]
    output = args.output / run_id
    output.mkdir(parents=True)
    print(f"Run directory: {output}")
    device_label = "CUDA GPU" if args.device == "cuda" else "CPU"
    print(f"The 10 s window benchmark measures ASR time on the {device_label}.")
    if args.device == "cpu":
        print("Measure GPU timing separately on the meeting laptop.")
    print("Measure end-to-end delay from speech to the first correct visible English caption "
          "during a live call on the meeting laptop.")
    quality_issues = []
    with (output / "events.jsonl").open("x", encoding="utf-8") as log:
        def emit(event, **fields):
            record = {"time": datetime.now(timezone.utc).isoformat(), "run": run_id,
                      "event": event, **fields}
            print(json.dumps(record, ensure_ascii=False), file=log, flush=True)

        emit("start", model=args.model, device=args.device, compute_type=compute_type,
             samples=str(args.samples.resolve()), debug=args.debug, beam_size=1, word_timestamps=True)
        current_clip = None
        try:
            from faster_whisper import WhisperModel
            from faster_whisper.audio import decode_audio
            model = WhisperModel(args.model, device=args.device, compute_type=compute_type,
                                 local_files_only=args.local_files_only)
            with (output / "results.csv").open("x", encoding="utf-8", newline="") as results:
                writer = None
                for expected, clip, text_file, allowed in SAMPLES:
                    current_clip = clip
                    path = args.samples / clip
                    reference = (args.samples / text_file).read_text(encoding="utf-8-sig")
                    emit("input", clip=clip, reference=text_file)
                    row = evaluate(model, decode_audio(str(path)), reference, path, expected,
                                   allowed, emit, args.debug)
                    row["gpu_memory_used_mib"] = gpu_memory_mib() if args.device == "cuda" else None
                    if writer is None:
                        writer = csv.DictWriter(results, fieldnames=row.keys())
                        writer.writeheader()
                    writer.writerow(row)
                    results.flush()
                    emit("result", **row)
                    checks = quality_checks(row)
                    print_quality_report(row, checks)
                    quality_issues.extend((clip, criterion, verdict) for criterion, _, verdict in checks
                                          if verdict != "pass")
            emit("complete")
        except Exception as error:
            emit("error", clip=current_clip, detail=str(error))
            print(f"Evaluation stopped: {error}", file=sys.stderr)
            return 1
    if any(verdict == "miss" for _, _, verdict in quality_issues):
        overall_verdict = "miss"
    elif quality_issues:
        overall_verdict = "unmeasured"
    else:
        overall_verdict = "pass"
    print(f"Overall ASR quality: {overall_verdict}")
    for clip, criterion, verdict in quality_issues:
        print(f"  {clip}: {criterion} ({verdict})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
