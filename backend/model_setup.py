"""Check local inference assets or convert a local NLLB checkpoint."""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "models"
TOKENIZER_FILES = (
    "tokenizer_config.json", "tokenizer.json", "sentencepiece.bpe.model",
    "special_tokens_map.json", "added_tokens.json",
)


def require_file(path):
    if not path.is_file():
        raise ValueError(f"Missing or empty file: {path}")
    pointer = b"version https://git-lfs.github.com/spec/v1"
    with path.open("rb") as asset:
        prefix = asset.read(len(pointer))
    if not prefix:
        raise ValueError(f"Missing or empty file: {path}")
    if prefix == pointer:
        raise ValueError(f"Expected local asset bytes but found a Git LFS pointer at {path}")


def read_config(path):
    require_file(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeError, ValueError) as error:
        raise ValueError(f"Invalid JSON: {path}") from error
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return data


def check_whisper(directory):
    require_file(directory / "model.bin")
    read_config(directory / "config.json")
    require_file(directory / "vocabulary.json")
    read_config(directory / "tokenizer.json")
    read_config(directory / "preprocessor_config.json")


def check_translation(directory):
    require_file(directory / "model.bin")
    read_config(directory / "config.json")
    if (directory / "shared_vocabulary.json").exists():
        require_file(directory / "shared_vocabulary.json")
    else:
        require_file(directory / "source_vocabulary.json")
        require_file(directory / "target_vocabulary.json")


def check_tokenizer(directory):
    read_config(directory / "tokenizer_config.json")
    if (directory / "tokenizer.json").exists():
        read_config(directory / "tokenizer.json")
    else:
        require_file(directory / "sentencepiece.bpe.model")


def check_models(directory):
    errors = []
    for name, check in (("whisper", check_whisper), ("nllb", check_translation),
                        ("nllb-tokenizer", check_tokenizer)):
        try:
            check(directory / name)
        except (OSError, ValueError) as error:
            errors.append(str(error))
    if errors:
        raise ValueError("\n".join(errors))


def check_nllb_checkpoint(directory):
    config = read_config(directory / "config.json")
    expected = {"model_type": "m2m_100", "d_model": 1024, "encoder_layers": 12,
                "decoder_layers": 12, "vocab_size": 256206}
    if any(config.get(key) != value for key, value in expected.items()):
        raise ValueError(f"Expected an NLLB-200 distilled 600M checkpoint in {directory}")
    check_tokenizer(directory)
    for name in ("model.safetensors", "pytorch_model.bin"):
        weights = directory / name
        index = directory / (name + ".index.json")
        if weights.exists():
            require_file(weights)
            return
        if index.exists():
            mapping = read_config(index).get("weight_map")
            if not isinstance(mapping, dict) or not mapping or any(
                not isinstance(name, str) or not name.endswith(weights.suffix)
                or Path(name).name != name for name in mapping.values()
            ):
                raise ValueError(f"Expected local weight shard filenames in {index}")
            for shard in sorted(set(mapping.values())):
                require_file(directory / shard)
            return
    raise ValueError(f"Missing Transformers model weights in {directory}")


def convert_transformers(checkpoint, destination):
    # The converter loads the checkpoint through Transformers. Set offline mode
    # before importing either library so any Hub call is rejected locally.
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    try:
        from ctranslate2.converters import TransformersConverter
    except ImportError as error:
        raise RuntimeError("Install requirements-convert.txt to convert NLLB weights.") from error

    TransformersConverter(str(checkpoint), trust_remote_code=False).convert(
        str(destination), quantization="int8", force=False,
    )


def convert_nllb(checkpoint, directory):
    destinations = directory / "nllb", directory / "nllb-tokenizer"
    for destination in destinations:
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(f"Model destination already exists: {destination}")
    checkpoint = checkpoint.resolve()
    check_nllb_checkpoint(checkpoint)
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".nllb-", dir=directory) as temporary:
        staged_mt = Path(temporary) / "nllb"
        staged_tokenizer = Path(temporary) / "nllb-tokenizer"
        staged_tokenizer.mkdir()
        for name in TOKENIZER_FILES:
            source = checkpoint / name
            if source.is_file():
                shutil.copyfile(source, staged_tokenizer / name)
        convert_transformers(checkpoint, staged_mt)
        check_translation(staged_mt)
        check_tokenizer(staged_tokenizer)

        with ExitStack() as rollback:
            # Reserve both new directories before publishing either model.
            for destination in destinations:
                destination.mkdir()
                rollback.callback(shutil.rmtree, destination)
            for staged, destination in zip((staged_mt, staged_tokenizer), destinations):
                for asset in staged.iterdir():
                    asset.rename(destination / asset.name)
            rollback.pop_all()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models-dir", type=Path, default=MODELS,
                        help="Asset root (default: models/ in this repository)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="Check asset files without loading a model")
    convert = commands.add_parser("convert-nllb", help="Convert a local Transformers checkpoint to int8")
    convert.add_argument("checkpoint", type=Path, help="Existing NLLB-200 distilled 600M directory")
    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            check_models(args.models_dir)
            print(f"Whisper, NLLB, and tokenizer files found in {args.models_dir}.")
        else:
            convert_nllb(args.checkpoint, args.models_dir)
            print(f"Saved NLLB int8 weights and tokenizer in {args.models_dir}.")
    except Exception as error:
        print(f"Model setup failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
