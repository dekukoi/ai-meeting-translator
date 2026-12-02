# AI meeting translator

Run live Italian, English, and Vietnamese captions from a single audio source on your laptop. Choose up to two spoken languages. English stays visible as a caption pane and serves as the translation pivot for Italian ↔ Vietnamese.

## Start with the scripted demo

Open the [recorded demo](docs/demo.html) for a 16-second replay of the meeting page. It plays locally from a file. To try the controls yourself, start the app below.

Run this from the repository root with Python 3.10 or newer.

```sh
python3 -m backend.app
```

Open `http://127.0.0.1:8765` in a browser. Choose **Guided demo · scripted captions** and select **Start meeting**. The demo uses the standard library and runs without model files or an audio device. With the default spoken languages, it shows an Italian turn with a pause, a Vietnamese turn, and a return to Italian. Let the demo finish or click **Stop meeting** to save the final captions. For a different port, pass `--port 8766` and open the corresponding local address.

## Use real audio

Follow the [model setup](docs/model-setup.md) to provision local inference. The [backend guide](backend/README.md) covers Linux audio prerequisites, recordings, diagnostics, and verification. In the page, select a recording, microphone, or speaker monitor. The [frontend guide](frontend/README.md) explains the caption and lock controls.

Stop or wait for a recording to end, then use **Download transcript**. Each run stores diagnostics in `meetings/<run-id>/events.jsonl` and writes `meetings/<run-id>/transcript.md` when final caption text is available. The option in **Settings** to log caption text is off by default.

## Verify locally

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s backend/tests -v
node frontend/tests/client.test.cjs
```

The suite uses synthetic audio and deterministic model substitutes. It exercises the meeting lifecycle, parsing and serving HTTP requests, and saving Markdown without device access or model downloads. For measurements on the recordings and a real call, follow the [caption review guide](docs/review-captions.md).
