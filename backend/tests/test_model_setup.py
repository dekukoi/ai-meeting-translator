import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

from backend import model_setup
from backend.app.engines import LocalModels


ROOT = Path(__file__).resolve().parents[2]


class ModelSetupTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="model-test-", dir=ROOT / ".scratch")
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.models = self.work / "models"

    def write_asset(self, directory, name, content="fixture"):
        directory.mkdir(parents=True, exist_ok=True)
        (directory / name).write_text(content, encoding="utf-8")

    def write_whisper(self):
        whisper = self.models / "whisper"
        for name in ("model.bin", "config.json", "vocabulary.json", "tokenizer.json", "preprocessor_config.json"):
            self.write_asset(whisper, name, "{}")
        return whisper

    def write_checkpoint(self):
        checkpoint = self.work / "checkpoint"
        config = {"model_type": "m2m_100", "d_model": 1024, "encoder_layers": 12,
                  "decoder_layers": 12, "vocab_size": 256206}
        self.write_asset(checkpoint, "config.json", json.dumps(config))
        self.write_asset(checkpoint, "tokenizer_config.json", "{}")
        self.write_asset(checkpoint, "sentencepiece.bpe.model", "local tokenizer")
        self.write_asset(checkpoint, "model.safetensors")
        return checkpoint

    def run_setup(self, *arguments):
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            status = model_setup.main(["--models-dir", str(self.models), *arguments])
        return status, (output if status == 0 else errors).getvalue()

    def test_checks_report_missing_assets_from_all_three_directories(self):
        status, message = self.run_setup("check")

        self.assertEqual(status, 1)
        for path in ("whisper/model.bin", "nllb/model.bin", "nllb-tokenizer/tokenizer_config.json"):
            self.assertIn(path, message)
        self.assertFalse(self.models.exists())

    def test_check_rejects_a_whisper_weight_pointer(self):
        whisper = self.write_whisper()
        self.write_asset(whisper, "model.bin", "version https://git-lfs.github.com/spec/v1\n")

        status, message = self.run_setup("check")

        self.assertEqual(status, 1)
        self.assertIn("Git LFS pointer", message)
        self.assertIn("whisper/model.bin", message)

    def test_conversion_uses_int8_and_offline_mode_then_checks_complete_assets(self):
        checkpoint = self.write_checkpoint()
        self.write_whisper()
        ctranslate2 = ModuleType("ctranslate2")
        converters = ModuleType("ctranslate2.converters")
        converters.TransformersConverter = Mock()

        def write_conversion(output, *, quantization, force):
            self.assertEqual(os.environ["HF_HUB_OFFLINE"], "1")
            self.assertEqual(os.environ["TRANSFORMERS_OFFLINE"], "1")
            self.assertEqual(quantization, "int8")
            self.assertFalse(force)
            for name in ("model.bin", "config.json", "shared_vocabulary.json"):
                self.write_asset(Path(output), name, "{}")

        converters.TransformersConverter.return_value.convert.side_effect = write_conversion
        with patch.dict(sys.modules, {"ctranslate2": ctranslate2, "ctranslate2.converters": converters}), \
                patch.dict(os.environ):
            status, message = self.run_setup("convert-nllb", str(checkpoint))

        self.assertEqual(status, 0, message)
        converters.TransformersConverter.assert_called_once_with(str(checkpoint), trust_remote_code=False)
        self.assertEqual((self.models / "nllb-tokenizer" / "sentencepiece.bpe.model").read_text(),
                         "local tokenizer")
        self.assertFalse((self.models / "nllb-tokenizer" / "model.safetensors").exists())
        self.assertEqual(self.run_setup("check")[0], 0)

    def test_existing_destination_prevents_conversion_and_keeps_model_bytes(self):
        checkpoint = self.write_checkpoint()
        existing = self.models / "nllb-tokenizer"
        self.write_asset(existing, "tokenizer.json", "previous tokenizer")

        with patch("backend.model_setup.convert_transformers") as convert:
            status, message = self.run_setup("convert-nllb", str(checkpoint))

        self.assertEqual(status, 1)
        self.assertIn("already exists", message)
        convert.assert_not_called()
        self.assertEqual((existing / "tokenizer.json").read_text(), "previous tokenizer")
        self.assertEqual(list(self.models.iterdir()), [existing])

    def test_invalid_conversion_leaves_no_partial_directories(self):
        checkpoint = self.write_checkpoint()

        def incomplete_conversion(checkpoint, destination):
            self.write_asset(destination, "model.bin")

        with patch("backend.model_setup.convert_transformers", side_effect=incomplete_conversion):
            status, message = self.run_setup("convert-nllb", str(checkpoint))

        self.assertEqual(status, 1)
        self.assertIn("config.json", message)
        self.assertEqual(list(self.models.iterdir()), [])

    def test_checkpoint_index_requires_local_shards_before_conversion(self):
        checkpoint = self.write_checkpoint()
        (checkpoint / "model.safetensors").unlink()
        shard = "model-00001-of-00001.safetensors"
        self.write_asset(checkpoint, "model.safetensors.index.json", json.dumps({"weight_map": {"test": shard}}))

        with patch("backend.model_setup.convert_transformers") as convert:
            status, message = self.run_setup("convert-nllb", str(checkpoint))
        self.assertEqual(status, 1)
        self.assertIn(shard, message)
        convert.assert_not_called()

    def test_runtime_checks_whisper_tokenizer_before_loading_dependencies(self):
        whisper = self.write_whisper()
        (whisper / "tokenizer.json").unlink()
        (self.models / "nllb").mkdir()
        (self.models / "nllb-tokenizer").mkdir()

        with patch("backend.app.engines.MODELS", self.models), patch.dict(sys.modules, {"ctranslate2": None}):
            with self.assertRaisesRegex(ValueError, "whisper/tokenizer.json"):
                LocalModels("cpu")

    def test_evaluator_offline_requires_local_whisper_assets(self):
        output = self.work / "eval"
        result = subprocess.run([
            sys.executable, "-B", "eval_asr.py", "--local-files-only", "--model", "large-v3-turbo",
            "--output", str(output),
        ], cwd=ROOT, capture_output=True, text=True, check=False)

        self.assertEqual(result.returncode, 2)
        self.assertIn("Missing or empty file", result.stderr)
        self.assertIn("model.bin", result.stderr)
        self.assertFalse(output.exists())
