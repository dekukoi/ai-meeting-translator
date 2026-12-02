"""One selectable local input, delivered as 16 kHz mono signed little-endian PCM."""
import json
from pathlib import Path
import selectors
import subprocess

from .captions import FRAME_BYTES, RATE
from .engines import DEMO, ROOT

CLIPS = {
    "clip:it": ("Italian sample", "italian_audio.mp3"),
    "clip:vi": ("Vietnamese sample", "native-vietnamse.mp3"),
    "clip:en": ("Accented English sample", "english-with-vietnamese-accent.mp3"),
}
SAMPLES = ROOT / "ai-translator-sample-audio"


def sources():
    items = [{"id": "demo", "label": "Guided demo · scripted captions"}]
    for key, (label, file) in CLIPS.items():
        if (SAMPLES / file).is_file():
            items.append({"id": key, "label": label})
    try:
        raw = subprocess.check_output(["pactl", "--format=json", "list", "sources"],
                                      timeout=3, stderr=subprocess.DEVNULL)
        for device in json.loads(raw):
            kind = "Speaker monitor" if device["name"].endswith(".monitor") else "Microphone / input"
            items.append({"id": "pulse:" + device["name"], "label": f"{kind} · {device['description']}"})
        return items, None
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return items, "Audio devices unavailable. Check PulseAudio or PipeWire and pactl."


def _launch(command):
    return subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)


def _start_recording(file):
    try:
        return "ffmpeg", _launch([
            "ffmpeg", "-nostdin", "-loglevel", "error", "-re", "-i", str(file),
            "-vn", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "pipe:1",
        ])
    except FileNotFoundError:
        pass

    try:
        # Keep pipeline messages off the PCM pipe and emit audio at its presentation time.
        return "gst-launch-1.0", _launch([
            "gst-launch-1.0", "-q", "uridecodebin", f"uri={file.as_uri()}",
            "!", "audioconvert", "!", "audioresample", "!",
            f"audio/x-raw,format=S16LE,rate={RATE},channels=1", "!", "fdsink", "fd=1", "sync=true",
        ])
    except FileNotFoundError as error:
        raise RuntimeError("Install FFmpeg or GStreamer (gst-launch-1.0 and MP3 plugins) "
                           "to play recordings.") from error


def frames(source, stop):
    if source == "demo":
        for _ in DEMO:
            for index in range(40):
                if stop.wait(0.1):
                    return
                yield (b"\x00\x08" if index < 30 else b"\x00\x00") * (FRAME_BYTES // 2)
        return
    if stop.is_set():
        return
    if source in CLIPS:
        file = SAMPLES / CLIPS[source][1]
        decoder, process = _start_recording(file)
    else:
        process = _launch(["parec", "--raw", f"--rate={RATE}", "--channels=1", "--format=s16le",
                           "--latency-msec=100", "--device", source.removeprefix("pulse:")])
    with process:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                buf = bytearray()
                while not stop.is_set():
                    if not selector.select(timeout=0.15):
                        continue
                    if stop.is_set():
                        return
                    piece = process.stdout.read(FRAME_BYTES - len(buf))
                    if not piece:
                        if len(buf) >= 2:
                            yield bytes(buf[:len(buf) // 2 * 2])
                        while process.poll() is None and not stop.wait(0.05):
                            pass
                        if stop.is_set():
                            return
                        if source in CLIPS:
                            if process.returncode:
                                raise RuntimeError(f"Could not decode {file.name} with {decoder} "
                                                   f"(exit status {process.returncode}).")
                        elif process.returncode or source.startswith("pulse:"):
                            raise RuntimeError("parec lost its audio source")
                        return
                    buf.extend(piece)
                    if len(buf) == FRAME_BYTES:
                        yield bytes(buf)
                        buf.clear()
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
