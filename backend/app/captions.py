"""Meeting configuration, speech boundaries and transcript export."""
from array import array
from collections import deque
from dataclasses import dataclass, field
from math import sqrt
import sys

LANGUAGES = {"it": "Italiano", "en": "English", "vi": "Tiếng Việt"}
RATE = 16000
FRAME_SAMPLES = 1600
FRAME_BYTES = FRAME_SAMPLES * 2
INPUT_ROLES = {"desktop": "Other speaker", "mic": "You"}


@dataclass(frozen=True)
class Options:
    allowed: tuple
    panes: tuple
    lock: str | None
    mode: str
    shared: str = "en"

    @classmethod
    def parse(cls, data):
        if not isinstance(data, dict):
            raise ValueError("Expected meeting settings")
        allowed, panes = data.get("allowed"), data.get("panes")
        for items in (allowed, panes):
            if not isinstance(items, list) or not all(isinstance(v, str) and v in LANGUAGES for v in items):
                raise ValueError("Choose Italian, English or Vietnamese")
            if len(items) != len(set(items)):
                raise ValueError("Each language may be selected once")
        shared = data.get("shared", "en")
        if not 1 <= len(allowed) <= 2 or shared not in panes:
            raise ValueError("Choose one or two spoken languages and keep the shared pane visible")
        lock, mode = data.get("lock"), data.get("mode")
        if lock is not None and lock not in allowed:
            raise ValueError("Lock to one of the selected spoken languages")
        if mode not in ("live", "hybrid"):
            raise ValueError("Choose live or hybrid captions")
        return cls(tuple(allowed), tuple(panes), lock, mode, shared)


def choose_language(scores, allowed, previous, lock):
    if lock:
        return lock, "lock"
    if len(allowed) == 1:
        return allowed[0], "only allowed language"
    best = max(allowed, key=lambda lang: scores[lang])
    # Whisper scores include languages outside the meeting. Apply the margin
    # to the share of probability assigned to the allowed languages.
    allowed_total = sum(scores[lang] for lang in allowed)
    if previous in allowed and scores[best] - scores[previous] <= 0.15 * allowed_total:
        return previous, "ambiguous, retained language turn"
    return best, "highest allowed score"


@dataclass(frozen=True)
class Chunk:
    start: int  # samples from capture start
    pcm: bytes
    final: bool


class Segmenter:
    """100 ms PCM frames, short pre-roll and bounded rolling speech chunks."""
    def __init__(self, threshold=220, *, speech_detector=None, max_seconds=15):
        self.is_speech = speech_detector if speech_detector is not None else lambda pcm: pcm_level(pcm) >= threshold
        self.max_samples = RATE * max_seconds
        self.offset = 0
        self.preroll = deque(maxlen=2)
        self.audio = bytearray()
        self.start = self.quiet = self.since_update = 0

    def feed(self, pcm):
        sample_count = len(pcm) // 2
        if not sample_count:
            return None
        speech = self.is_speech(pcm)
        self.offset += sample_count
        if not self.audio:
            if not speech:
                self.preroll.append(pcm)
                return None
            self.audio.extend(b"".join(self.preroll))
            self.preroll.clear()
            self.start = self.offset - sample_count - len(self.audio) // 2
        self.audio.extend(pcm)
        self.quiet = 0 if speech else self.quiet + sample_count
        self.since_update += sample_count
        if self.quiet >= RATE * 0.6 or len(self.audio) >= 2 * self.max_samples:
            return self.finish()
        if self.since_update >= RATE:
            self.since_update = 0
            return self.current()
        return None

    def current(self):
        if self.audio:
            return Chunk(self.start, bytes(self.audio), False)

    def finish(self):
        if not self.audio:
            return None
        chunk = Chunk(self.start, bytes(self.audio), True)
        self.audio.clear()
        self.quiet = self.since_update = 0
        return chunk


def pcm_level(pcm):
    samples = array("h", pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    return sqrt(sum(v * v for v in samples) / len(samples))


@dataclass
class Paragraph:
    lang: str
    start: int
    texts: dict = field(default_factory=dict)
    input: str | None = None

    def append(self, texts):
        for lang, text in texts.items():
            if text:
                self.texts[lang] = (self.texts.get(lang, "") + " " + text).strip()

    def view(self):
        view = {"lang": self.lang, "start": self.start / RATE, "texts": dict(self.texts)}
        if self.input is not None:
            view["input"] = self.input
        return view


def markdown(paragraphs, run_id):
    lines = ["# Meeting transcript", "", run_id, ""]
    for p in paragraphs:
        seconds = p.start // RATE
        heading = f"## {seconds // 60:02}:{seconds % 60:02} · {LANGUAGES[p.lang]}"
        if p.input is not None:
            heading += f" · {INPUT_ROLES[p.input]}"
        lines.extend([heading, ""])
        for lang in (p.lang, *(code for code in LANGUAGES if code != p.lang)):
            if lang in p.texts:
                lines.extend([f"**{LANGUAGES[lang]}**  ", p.texts[lang], ""])
    return "\n".join(lines)
