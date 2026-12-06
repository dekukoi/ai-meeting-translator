# Set up local speech and translation models

Use Python 3.10 or newer from the repository root. The guided demo runs with the Python standard library. Real audio needs faster-whisper and CTranslate2. Use these commands to install the inference dependencies from a local wheelhouse containing the requirements and their dependencies.

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install --no-index --find-links ./wheelhouse -r requirements.txt
```

For conversion, install `requirements-convert.txt` with the same pip command. This adds PyTorch. A CPU build is sufficient for conversion. For NVIDIA inference, provide the CUDA and cuDNN libraries required by the CTranslate2 wheel in your environment. The app uses `int8_float16` for Whisper on NVIDIA, `int8` for Whisper on CPU, and `int8` for NLLB on CPU in both modes.

## Place Whisper files

Start with a local **multilingual Whisper large-v3-turbo already converted to CTranslate2**. Set `whisper_source` to the directory containing the five files below. The destination must be new. `mkdir` guards the copy so an existing model directory is preserved.

```sh
whisper_source="$PWD/models/source-whisper"
mkdir -p models
mkdir models/whisper && cp "$whisper_source/model.bin" \
  "$whisper_source/config.json" "$whisper_source/vocabulary.json" \
  "$whisper_source/tokenizer.json" "$whisper_source/preprocessor_config.json" models/whisper/
```

Keep the tokenizer and preprocessor config from the same Whisper export. They supply the local tokenization and the model’s expected audio feature settings.

## Convert NLLB to int8

Set `checkpoint` to a local Transformers export of **NLLB-200 distilled 600M**. It needs `config.json`, `tokenizer_config.json`, `tokenizer.json` or `sentencepiece.bpe.model`, and either `model.safetensors` or `pytorch_model.bin`. A standard Hugging Face index and all its shards also work. Include any tokenizer sidecar files from the same export.

```sh
python3 -m pip install --no-index --find-links ./wheelhouse -r requirements-convert.txt
checkpoint="$PWD/models/source-nllb"
python3 -m backend.model_setup convert-nllb "$checkpoint"
```

The command produces CTranslate2 weights in `models/nllb` and the matching Transformers tokenizer files in `models/nllb-tokenizer`. It runs offline and requires both destination directories to be absent. An existing local CTranslate2 NLLB int8 export can also be placed directly in `models/nllb`, with its matching tokenizer placed in `models/nllb-tokenizer`.

## Check and run

```sh
python3 -m backend.model_setup check
python3 -m backend.app
```

`check` reports missing or empty assets, Git LFS placeholders, and invalid JSON in the configuration and tokenizer files. It requires only the standard library and does not load the model weights or initialize a GPU. Starting a meeting with real audio exercises model loading and inference. To inspect assets staged elsewhere, run `python3 -m backend.model_setup --models-dir ./other-models check`. The app uses the repository’s `models/` directory.

For offline evaluation with the same Whisper files, run the bundled clips on CPU as follows.

```sh
python3 eval_asr.py --model models/whisper --local-files-only --device cpu
```

Select **CPU** under **Advanced setup → Recognition device** to run the meeting pipeline without NVIDIA CUDA. See the [backend guide](../backend/README.md) for recording and live-capture dependencies.

## Run recognition on NVIDIA

Run `nvidia-smi` in the terminal that will start the meeting server. A GPU listed there confirms driver access. If the app reports that `libcublas.so.12` is missing, make the CUDA 12 runtime libraries visible when launching the server. See the [faster-whisper GPU requirements](https://github.com/SYSTRAN/faster-whisper#gpu).

On the tested Linux laptop, an existing Ollama installation provided compatible CUDA 12 libraries. If that directory exists on your machine, start the server with:

```sh
LD_LIBRARY_PATH="/usr/local/lib/ollama/cuda_v12${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
  .venv/bin/python -m backend.app
```

Select **NVIDIA GPU** under **Advanced setup → Recognition device** and start a sample recording to verify inference. The selector puts Whisper recognition on the GPU. Translation still uses the CPU.
