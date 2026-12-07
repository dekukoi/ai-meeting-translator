# AI meeting translator

Run live Italian, English, and Vietnamese captions from a single audio source on your laptop. Choose the spoken languages and one shared language. The app transcribes each speaker and translates directly into the shared language when needed.

## Run the app in demo mode

The interactive demo needs Python 3.10 or newer and a browser. It uses scripted captions, so you can run it without installing Python packages, downloading models, or connecting a microphone.

1. Open a terminal in the `ai-meeting-translator` folder, where this `README.md` lives. Start the server and leave the terminal open.

   ```sh
   python3 -m backend.app
   ```

2. When the terminal prints `Meeting translator: http://127.0.0.1:8765`, open [http://127.0.0.1:8765](http://127.0.0.1:8765) in your browser.
3. Under **Meeting setup**, select **Guided demo** under **Audio source** and click **Start demo**. Keep the default spoken languages for an Italian → Vietnamese → Italian example. The demo finishes in about 16 seconds and enables **Download transcript** above the captions.

Press **Ctrl+C** in the terminal to shut down the server. If port 8765 is already in use, run `python3 -m backend.app --port 8766` and open [http://127.0.0.1:8766](http://127.0.0.1:8766).

## Run captions on recordings or live audio

1. Install the inference packages and prepare the local Whisper and NLLB models. From the repository root, run `python3 -m backend.model_setup check` to check that the model files are in place. [Model setup instructions](docs/model-setup.md)
2. Choose your input. The bundled recordings need FFmpeg or GStreamer with MP3 support. On Linux, a microphone or speaker monitor needs PulseAudio or compatible PipeWire, plus `pactl` and `parec`. A speaker monitor captures the remote voices playing through your headphones or speakers. Choose **Desktop Audio + Microphone** to capture playback and your voice together using the system default devices. [Audio setup](backend/README.md#audio-and-inference)
3. With the model setup environment active, run `python3 -m backend.app` and open [http://127.0.0.1:8765](http://127.0.0.1:8765). Pick the input under **Audio source** and select the languages you expect to hear. Set **Advanced setup → Recognition device** to **CPU** if you are running without a configured NVIDIA GPU. Click **Start meeting**. [Meeting controls](frontend/README.md)

Click **Stop meeting** or wait for the recording to end, then choose **Download transcript**. The app saves diagnostics to `meetings/<run-id>/events.jsonl` and final text to `meetings/<run-id>/transcript.md` when available. Meetings started from the browser include caption text in the local evaluation log.

## Verify locally

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s backend/tests -v
node frontend/tests/client.test.cjs
```

The suite uses synthetic audio and deterministic model substitutes. It exercises the meeting lifecycle, parsing and serving HTTP requests, and saving Markdown without device access or model downloads. For measurements on the recordings and a real call, follow the [caption review guide](docs/review-captions.md).

## Completing a ticket

Always close the GitHub issue as completed once its work is implemented, verified, and reviewed. Record the verification result on the issue before closing it. Close a parent issue when its child tickets and its own acceptance criteria are complete.
