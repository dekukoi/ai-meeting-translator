"""Prepare and score a local ten-sentence caption review from meeting events."""
import argparse
import csv
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING
import json
import math
from pathlib import Path

from .app.audio import CLIPS, SAMPLES


SAMPLE_COUNT = 10
MEANING_MINIMUM = 8
DELAY_LIMIT = 5.0
FIELDS = ("run", "sample", "sentence", "detail", "audio_offset_s", "first_correct_revision",
          "meaning", "numbers", "dates", "negations")


@dataclass(frozen=True)
class Caption:
    revision: int
    start: float
    end: float
    published: float
    publication_elapsed: float
    final: bool
    text: str


def seconds(value):
    if type(value) not in (int, float) or value < 0:
        raise ValueError("Expected a nonnegative time in seconds")
    try:
        if math.isfinite(value):
            return value
    except OverflowError:
        pass
    raise ValueError("Expected a finite time in seconds")


def read_events(path):
    events = []
    with path.open(encoding="utf-8") as source:
        for line_number, line in enumerate(source, 1):
            try:
                record = json.loads(line)
                if not isinstance(record, dict) or not isinstance(record.get("event"), str):
                    raise ValueError
            except ValueError:
                raise ValueError(f"Invalid event on line {line_number}") from None
            events.append(record)
    if not events or events[0]["event"] != "start":
        raise ValueError("Missing meeting start event")
    return events


def english_captions(events):
    starts = [event for event in events if event["event"] == "capture_start"]
    if not starts:
        return {}, None, ["Missing capture_start event"]
    if len(starts) != 1:
        raise ValueError("Expected one capture_start event")
    origin = seconds(starts[0].get("elapsed"))
    captions = {}
    issues = []
    missing_text = False
    for event in events:
        kind = event["event"]
        english = ((kind == "recognition" and event.get("language") == "en") or
                   (kind == "translation" and event.get("target") == "en"))
        if not english or "presented" not in event:
            continue
        revision = event.get("revision")
        if type(revision) is not int or revision <= 0 or revision in captions:
            raise ValueError("Invalid or duplicate English presentation revision")
        start = seconds(event.get("start"))
        end = seconds(event.get("end"))
        presented = seconds(event["presented"])
        final = event.get("final")
        if start > end or presented < origin or type(final) is not bool:
            raise ValueError(f"Invalid English presentation data for revision {revision}")
        caption = event.get("text")
        if not isinstance(caption, str) or not caption.strip():
            missing_text = True
            caption = "[debug text missing]"
        captions[revision] = Caption(revision, start, end, round(presented - origin, 3), presented, final, caption)
    if missing_text:
        issues.append("Missing debug text for one or more published English captions")
    if not captions:
        issues.append("No published English captions found")
    return captions, origin, issues


def browser_observations(events, captions, origin):
    pages = {}
    if origin is None:
        return pages
    for event in events:
        if event["event"] != "browser_observation":
            continue
        page, revision = event.get("page"), event.get("revision")
        if (not isinstance(page, str) or not page.strip() or not page.isprintable() or
                type(revision) is not int or revision not in captions):
            raise ValueError("Invalid browser observation page or English revision")
        received = seconds(event.get("elapsed"))
        # Publication timestamps have millisecond precision in the event log.
        if received < origin or round(received, 3) < captions[revision].publication_elapsed:
            raise ValueError(f"Browser observation preceded publication of revision {revision}")
        received_from_capture = Decimal(str(received)) - Decimal(str(origin))
        page_receipts = pages.setdefault(page, {})
        page_receipts[revision] = min(received_from_capture, page_receipts.get(revision, received_from_capture))
    return pages


def format_upper_bound(delay):
    milliseconds = (delay * 1000).to_integral_value(rounding=ROUND_CEILING)
    return f"{milliseconds / 1000:.3f} s"


def run_issues(events, audio):
    start = events[0]
    source = start.get("source")
    issues = []
    if source == "demo" or start.get("models") == "scripted":
        issues.append("Guided demo uses scripted captions and cannot qualify as a real run")
    elif (not isinstance(source, str) or not source.startswith(("clip:", "pulse:")) or
          start.get("models") != "whisper/nllb"):
        issues.append("Run does not identify a real audio source and the local models")
    if start.get("debug") is not True:
        issues.append("Debug caption logging was disabled")
    last_run_event = next(event for event in reversed(events) if event["event"] != "browser_observation")
    if last_run_event["event"] != "stop" or any(event["event"] == "error" for event in events):
        issues.append("Meeting log is unfinished or recorded an error")
    if audio is None and isinstance(source, str) and source in CLIPS:
        audio = SAMPLES / CLIPS[source][1]
    try:
        if audio is None or not audio.is_file():
            raise OSError
        with audio.open("rb") as recording:
            if not recording.read(1):
                raise OSError
    except OSError:
        issues.append("Missing or unreadable matching source audio (use --audio)")
    return issues, audio


def prepare(path, notes, run, captions, audio, events, pages):
    with notes.open("w", encoding="utf-8") as output:
        print(f"Run {run}", file=output)
        print(f"Source audio: {audio if audio is not None else '[missing]'}", file=output)
        print("Capture offsets and server publication times use seconds from listening start.", file=output)
        print("Browser receipt times bound when a revision appeared on the listed page.", file=output)
        for event in events:
            if event["event"] in ("start", "configure") and "options" in event:
                print(f"{event['event']} settings: {event['options']}", file=output)
        for caption in sorted(captions.values(), key=lambda item: item.revision):
            stage = "final" if caption.final else "draft"
            print(f"\nRevision {caption.revision} ({stage})  capture {caption.start:.3f}–{caption.end:.3f} s"
                  f"  published +{caption.published:.3f} s", file=output)
            for line in caption.text.splitlines():
                print(f"    {line}", file=output)
            for page, receipts in sorted(pages.items()):
                if caption.revision in receipts:
                    print(f"    {page}: receipt +{format_upper_bound(receipts[caption.revision])}", file=output)
    try:
        with path.open("x", encoding="utf-8", newline="") as output:
            writer = csv.writer(output)
            writer.writerow(FIELDS)
            writer.writerows((run, sample, "", "", "", "", "", "", "", "")
                             for sample in range(1, SAMPLE_COUNT + 1))
    except FileExistsError:
        print(f"Kept existing worksheet {path}")
    else:
        print(f"Worksheet {path}")
    print(f"English revisions {notes}")


def report_observations(pages, correct, judged, complete):
    if not pages:
        print("On-screen delay: unverified (no browser receipts)")
        return
    verified_pages = []
    late = False
    for page, receipts in sorted(pages.items()):
        print(f"Browser page {page}")
        observed = on_time = 0
        for sample in judged:
            if sample in correct:
                offset, revisions = correct[sample]
                earliest = min(((receipts[revision], revision) for revision in revisions if revision in receipts),
                               default=None)
                if earliest is not None:
                    received, revision = earliest
                    delay = received - offset
                    print(f"  Sample {sample} observed upper bound: {format_upper_bound(delay)} (revision {revision})")
                    observed += 1
                    on_time += delay <= DELAY_LIMIT
                    late |= delay > DELAY_LIMIT
                    continue
            print(f"  Sample {sample}: no receipt for an annotated correct revision")
        print(f"  Observed upper bounds within 5 s: {on_time}/{SAMPLE_COUNT} ({observed}/{SAMPLE_COUNT} have receipts)")
        if complete and on_time == SAMPLE_COUNT:
            verified_pages.append(page)
    if verified_pages:
        for page in verified_pages:
            print(f"On-screen delay: within 5 s for all 10 samples on page {page} (receipt upper bounds)")
    else:
        print("On-screen delay: unverified for all 10 samples on any single page")
    if late:
        print("Late receipts do not establish when the caption first appeared.")


def score(path, run, captions, issues, pages):
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.reader(source, strict=True)
        if tuple(next(reader, [])) != FIELDS:
            raise ValueError("Invalid worksheet columns")
        rows = list(reader)
    samples = {str(i) for i in range(1, SAMPLE_COUNT + 1)}
    if len(rows) != SAMPLE_COUNT or any(len(row) != len(FIELDS) for row in rows):
        raise ValueError("Expected exactly ten worksheet rows with all columns")
    if {row[1] for row in rows} != samples or any(row[0] != run for row in rows):
        raise ValueError("Worksheet must contain samples 1–10 for this run")

    delays, correct, meanings, intact, pending = {}, {}, {}, {}, []
    for values in rows:
        row = dict(zip(FIELDS, (value.strip() for value in values)))
        sample = row["sample"]
        try:
            if row["meaning"]:
                if row["meaning"] not in ("yes", "no"):
                    raise ValueError("meaning must be yes or no")
                meanings[sample] = row["meaning"] == "yes"
            facts = [row[field] for field in ("numbers", "dates", "negations")]
            if any(value not in ("", "yes", "no", "n/a") for value in facts):
                raise ValueError("numbers, dates and negations must be yes, no or n/a")
            if all(facts):
                intact[sample] = "no" not in facts

            offset = None
            if row["audio_offset_s"]:
                offset = seconds(float(row["audio_offset_s"]))
            selection = row["first_correct_revision"]
            if selection == "never":
                if offset is not None:
                    delays[sample] = None
            elif selection:
                revisions = []
                for value in selection.split(","):
                    revision = value.strip()
                    if not revision.isascii() or not revision.isdecimal() or int(revision) not in captions:
                        raise ValueError("first_correct_revision must list published English revisions or never")
                    revisions.append(int(revision))
                if sorted(set(revisions)) != revisions:
                    raise ValueError("Correct English revisions must be distinct and in publication order")
                if offset is not None:
                    for revision in revisions:
                        caption = captions[revision]
                        if not caption.start <= offset <= caption.end or offset > caption.published:
                            raise ValueError("audio offset falls outside the selected revision's capture interval or after publication")
                    delays[sample] = round(captions[revisions[0]].published - offset, 3)
                    correct[sample] = (Decimal(str(offset)), revisions)
            if not all(row.values()):
                pending.append(sample)
        except ValueError as error:
            raise ValueError(f"Invalid annotation for sample {sample}: {error}") from None

    for sample, delay in delays.items():
        time = f"{delay:.3f} s (server publication)" if delay is not None else "never conveyed"
        print(f"Sample {sample} delay: {time}")
    on_time = sum(delay is not None and delay <= DELAY_LIMIT for delay in delays.values())
    print(f"Meaning preserved: {sum(meanings.values())}/{len(meanings)} judged (target at least 8/10)")
    print(f"Numbers, dates and negations intact: {sum(intact.values())}/{len(intact)} judged (target 10/10)")
    print(f"Server publication within 5 s: {on_time}/{len(delays)} judged (target 10/10)")
    report_observations(pages, correct, delays, complete=not pending and not issues)
    if pending:
        print(f"Unfinished review samples: {', '.join(pending)}")
    if pending or issues:
        print("Review incomplete")
        return 2
    if sum(meanings.values()) >= MEANING_MINIMUM and all(intact.values()) and on_time == SAMPLE_COUNT:
        print("Quality and server publication targets met")
        return 0
    print("One or more quality or server publication targets missed")
    return 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "score"))
    parser.add_argument("events", type=Path, help="meeting run's events.jsonl")
    parser.add_argument("--audio", type=Path, help="matching local recording (required for microphone/monitor)")
    args = parser.parse_args(argv)
    try:
        events = read_events(args.events)
        run = events[0].get("run")
        if not isinstance(run, str) or not run.strip():
            raise ValueError("Missing meeting run ID")
        captions, origin, issues = english_captions(events)
        pages = browser_observations(events, captions, origin)
        warnings, audio = run_issues(events, args.audio)
        issues.extend(warnings)
        for issue in issues:
            print(issue)
        worksheet = args.events.with_name("caption-review.csv")
        if args.action == "prepare":
            notes = args.events.with_name("english-revisions.txt")
            inputs = {path.resolve() for path in (args.events, audio) if path is not None}
            if notes.resolve() in inputs or worksheet.resolve() in inputs or notes.resolve() == worksheet.resolve():
                raise ValueError("Review paths overlap the event log, audio, or worksheet")
            prepare(worksheet, notes, run, captions, audio, events, pages)
            return 2 if issues else 0
        if not worksheet.is_file():
            raise ValueError("Unfinished review: use prepare to create the worksheet")
        return score(worksheet, run, captions, issues, pages)
    except (OSError, ValueError, csv.Error) as error:
        print(f"Review unavailable: {error}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
