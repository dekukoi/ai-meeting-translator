"""Local audio capture delivered as 16 kHz mono signed little-endian PCM."""
from collections import deque
from contextlib import closing
import json
from pathlib import Path
import selectors
import subprocess
from threading import Condition, Event, Thread
from time import monotonic

from .captions import FRAME_BYTES, RATE
from .engines import DEMO, ROOT

CLIPS = {
    "clip:it": ("Italian sample", "italian_audio.mp3"),
    "clip:vi": ("Vietnamese sample", "native-vietnamse.mp3"),
    "clip:en": ("Accented English sample", "english-with-vietnamese-accent.mp3"),
}
SAMPLES = ROOT / "ai-translator-sample-audio"


AUTO_OUTPUT = "pulse:@DEFAULT_MONITOR@"
AUTO_INPUT = "pulse:@DEFAULT_SOURCE@"
COMBINED = "desktop-and-mic"
DEFAULT_ROUTE_TIMEOUT = 3
DEFAULT_UNAVAILABLE = "System audio default unavailable. Refresh audio sources."


def default_device(source):
    output = source == AUTO_OUTPUT
    try:
        name = subprocess.check_output(["pactl", "get-default-sink" if output else "get-default-source"],
                                       timeout=2, stderr=subprocess.DEVNULL).decode().strip()
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if not name or (not output and name.endswith(".monitor")):
        return None
    return name + ".monitor" if output else name


def _wait_for_default_change(source, previous, stop):
    deadline = monotonic() + DEFAULT_ROUTE_TIMEOUT
    while not stop.is_set():
        name = default_device(source)
        if name and name != previous:
            return name
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise RuntimeError("parec lost its audio source" if name else DEFAULT_UNAVAILABLE)
        stop.wait(min(remaining, 0.25))


def sources():
    items = [{"id": "demo", "label": "Guided demo · scripted captions"}]
    for key, (label, file) in CLIPS.items():
        if (SAMPLES / file).is_file():
            items.append({"id": key, "label": label})
    try:
        raw = subprocess.check_output(["pactl", "--format=json", "list", "sources"],
                                      timeout=3, stderr=subprocess.DEVNULL)
        for device in json.loads(raw):
            name, description = device["name"], device["description"]
            output = name.endswith(".monitor")
            label = "Speaker monitor" if output else "Microphone / input"
            items.append({"id": "pulse:" + name, "label": f"{label} · {description}",
                          "kind": "output" if output else "input",
                          "device_name": description.removeprefix("Monitor of ") if output else description})
        physical = {item["id"] for item in items}
        for source in (AUTO_OUTPUT, AUTO_INPUT):
            name = default_device(source)
            if name and "pulse:" + name in physical:
                items.append({"id": source, "label": "Automatic (system default)", "target": "pulse:" + name})
        if {AUTO_OUTPUT, AUTO_INPUT} <= {item["id"] for item in items}:
            items.append({"id": COMBINED, "label": "Desktop Audio + Microphone"})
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


def frames(source, stop, on_route=None):
    if source == "demo":
        for _ in DEMO:
            for index in range(40):
                if stop.wait(0.1):
                    return
                yield (b"\x00\x08" if index < 30 else b"\x00\x00") * (FRAME_BYTES // 2)
        return
    if stop.is_set():
        return
    if source == COMBINED:
        yield from _combined_frames(stop, on_route)
        return
    if source in CLIPS:
        file = SAMPLES / CLIPS[source][1]
        decoder, process = _start_recording(file)
        yield from _read_pcm(process, stop, decoding=f"{file.name} with {decoder}")
        return

    automatic = source in (AUTO_INPUT, AUTO_OUTPUT)
    name = default_device(source) if automatic else source.removeprefix("pulse:")
    while not stop.is_set():
        if not name:
            raise RuntimeError(DEFAULT_UNAVAILABLE)
        # WirePlumber can silently move a named stream when the default changes.
        # Pin each recorder. Automatic capture chooses when to reopen on a new device.
        process = _launch(["parec", "--property=node.dont-reconnect=true", "--raw", f"--rate={RATE}", "--channels=1", "--format=s16le",
                           "--latency-msec=100", "--device", name])
        next_check = monotonic() + 1
        next_name = name
        unavailable_since = None

        def route_changed():
            nonlocal next_check, next_name, unavailable_since
            if monotonic() >= next_check:
                resolved = default_device(source)
                now = monotonic()
                next_check = now + 1
                if resolved:
                    unavailable_since = None
                    next_name = resolved
                elif unavailable_since is None:
                    unavailable_since = now
                elif now - unavailable_since >= DEFAULT_ROUTE_TIMEOUT:
                    raise RuntimeError(DEFAULT_UNAVAILABLE)
            return next_name != name

        announced = False
        for pcm in _read_pcm(process, stop, reroute=route_changed if automatic else None):
            if on_route and not announced:
                on_route("pulse:" + name)
                announced = True
            yield pcm
        if stop.is_set():
            return
        if not automatic:
            raise RuntimeError("parec lost its audio source")
        name = next_name if next_name != name else _wait_for_default_change(source, name, stop)


def _combined_frames(stop, on_route):
    done = Event()
    ready = Condition()
    inputs = [(AUTO_OUTPUT, "desktop", "Desktop Audio"), (AUTO_INPUT, "mic", "Microphone")]
    pending = deque(maxlen=8)
    failures = []

    def read(source, kind, label):
        try:
            with closing(frames(source, done)) as capture:
                for frame in capture:
                    if len(frame) == FRAME_BYTES:
                        with ready:
                            pending.append((kind, frame))
                            ready.notify()
            if not done.is_set():
                raise RuntimeError("capture ended")
        except Exception as error:
            with ready:
                failures.append(f"{label}: {error}")
                ready.notify()

    workers = [Thread(target=read, args=entry) for entry in inputs]
    announced = False
    try:
        for worker in workers:
            worker.start()
        while not stop.is_set():
            with ready:
                if failures:
                    raise RuntimeError(failures[0])
                if not pending:
                    ready.wait(timeout=0.1)
                    continue
                frame = pending.popleft()
            if on_route and not announced:
                on_route(COMBINED)
                announced = True
            yield frame
    finally:
        done.set()
        for worker in workers:
            if worker.ident is not None:
                worker.join()


def _read_pcm(process, stop, decoding=None, reroute=None):
    with process:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                buf = bytearray()
                while not stop.is_set():
                    if reroute and reroute():
                        return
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
                        if decoding and process.returncode:
                            raise RuntimeError(f"Could not decode {decoding} "
                                               f"(exit status {process.returncode}).")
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
