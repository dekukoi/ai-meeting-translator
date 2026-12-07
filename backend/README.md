# Backend

From the repository root, start the HTTP server with `python3 -m backend.app`. It binds to `127.0.0.1:8765` by default. Run `python3 -m backend.app --help` for the `--port` option. Ctrl+C asks an active meeting to finish before exiting. The [HTTP contract](../docs/api-contract.md) documents the state stream and controls.

## Audio and inference

| Input | Requirements |
| --- | --- |
| Guided demo | Python 3.10 or newer. Synthetic capture and built-in scripted captions. |
| Bundled recordings | `ffmpeg` on `PATH` or `gst-launch-1.0` on `PATH` with MP3 decoding support. Local models are required for real captions. |
| Microphone or speaker monitor | PulseAudio or PipeWire with PulseAudio compatibility, `pactl` for discovery, `parec` for capture, and local models. |

Install the playback decoder as a system dependency. Playback uses FFmpeg first and falls back to GStreamer when the `ffmpeg` executable is missing. If the decoder starts and cannot read the recording, the app reports a playback error.

For an in-person meeting, select the microphone. For a call, choose **Desktop Audio**. Automatic capture follows the current default output monitor or microphone. Choosing a named device pins capture to it. For both at once, select **Desktop Audio + Microphone**. The app detects speech and recognizes chunks independently on each input. To select a different audio source, stop the current meeting and start another. On Linux Mint, `pulseaudio-utils` provides `pactl` and `parec`.

In combined capture, each input has its own pause detection, five-second speech chunk limit, and draft. The first allowed language is for desktop audio and the last is for the microphone. An explicit language lock applies to both. Final chunks take priority over pending drafts on the shared inference worker.

The real pipeline expects a CTranslate2 Whisper model under `models/whisper`, a CTranslate2 NLLB model under `models/nllb`, and the matching Hugging Face tokenizer under `models/nllb-tokenizer`. Follow the [model setup](../docs/model-setup.md) for dependencies and preparation. Select **CPU** under **Advanced setup → Recognition device** to run Whisper on CPU. NVIDIA GPU mode uses `int8_float16` for Whisper. CPU mode uses `int8`. NLLB translation uses CPU in both modes.

## Logs and export

Each run has a UTC timestamp and unique suffix. Its `events.jsonl` records the source, settings, audio timing, language decisions, and failures. The meeting page enables caption-text logging for each run. API clients can use the optional boolean `debug` field to control it. Use the [caption review guide](../docs/review-captions.md) to interpret the timing and compare captions against the recording.

Stop and clean EOF both finish the open speech chunk. When final text exists, `meetings/<run-id>/transcript.md` contains the transcript and completed translations in speaking order. An input or inference failure reports the error in the page and can still leave a downloadable transcript of completed text.

## Verification

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m backend.app --help
PYTHONDONTWRITEBYTECODE=1 python3 eval_asr.py --help
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s backend/tests -v
```

Lifecycle tests drive the production segmenter and meeting worker with controlled PCM frames and model responses. The HTTP test sends request bytes through the production request handler in memory, including a reconnect and transcript download. The recording playback tests use controlled decoder processes to check FFmpeg preference, GStreamer fallback, decoder errors, and cleanup after Stop.

For an end-to-end check on the meeting laptop, install the local models, play the bundled recordings with the installed decoder, and check that Stop ends playback. Check discovery and capture with the actual microphone and speaker monitor.

Measure speech recognition on the recordings using the [ASR evaluation guide](../claude-docs/EVALUATION.md). Measure translation quality and English caption delay during playback and a real call using the [caption review guide](../docs/review-captions.md).

After `eval_asr.py` evaluates all three clips, **Overall ASR quality** summarizes word error rate, terminal punctuation, domain-term recall, and restricted language selection. The verdict is `pass` when every check passes, `miss` when any check misses, and `unmeasured` when some checks lack scores and every measured check passes. The summary lists the clip and criterion for each miss and unmeasured check. The 10-second recognition benchmark has its own timing verdict. Completed runs exit successfully for all three quality verdicts. An aborted evaluation exits with an error and omits the overall verdict.
