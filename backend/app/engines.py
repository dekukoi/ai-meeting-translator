"""Local inference and a deterministic, clearly labelled no-model demo."""
from importlib.util import find_spec

from ..model_setup import MODELS, ROOT, check_models

from .captions import FRAME_SAMPLES, RATE, choose_language

CODES = {"en": "eng_Latn", "vi": "vie_Latn", "it": "ita_Latn"}


def model_setup_issue():
    try:
        check_models(MODELS)
    except ValueError:
        return "model-files"
    packages = ("ctranslate2", "faster_whisper", "numpy", "sentencepiece", "transformers")
    if any(find_spec(package) is None for package in packages):
        return "python-packages"
    return None


class SpeechDetector:
    """Score each 100 ms frame with a short history for Silero's speech model."""

    def __init__(self):
        import numpy as np
        from faster_whisper.vad import get_vad_model

        self.model = get_vad_model()
        self.history = np.zeros(512 * 10, dtype="float32")
        self.np = np

    def __call__(self, pcm):
        self.history[:-FRAME_SAMPLES] = self.history[FRAME_SAMPLES:]
        self.history[-FRAME_SAMPLES:] = self.np.frombuffer(pcm, dtype="<i2") / 32768
        return bool(self.model(self.history)[-3:].max() >= 0.5)


class LocalModels:
    def __init__(self, device):
        self.device = device
        try:
            check_models(MODELS)
        except ValueError as error:
            raise ValueError(f"{error}\nSee docs/model-setup.md or choose Guided demo.") from error
        try:
            import ctranslate2
            from faster_whisper import WhisperModel
            from transformers import AutoTokenizer
        except ImportError as error:
            raise RuntimeError("Install requirements.txt for real audio. See docs/model-setup.md.") from error

        self.asr = WhisperModel(str(MODELS / "whisper"), device=device,
                                compute_type="int8_float16" if device == "cuda" else "int8",
                                local_files_only=True)
        self.mt = ctranslate2.Translator(str(MODELS / "nllb"), device="cpu",
                                         compute_type="int8", intra_threads=4)
        self.tokenizer = AutoTokenizer.from_pretrained(str(MODELS / "nllb-tokenizer"), local_files_only=True)

    def recognize(self, chunk, options, previous):
        import numpy as np
        audio = np.frombuffer(chunk.pcm, dtype="<i2").astype("float32") / 32768
        scores = {}
        if not options.lock and len(options.allowed) > 1:
            _, _, probabilities = self.asr.detect_language(audio=audio)
            by_lang = dict(probabilities)
            scores = {code: by_lang[code] for code in options.allowed}
        lang, reason = choose_language(scores, options.allowed, previous, options.lock)
        segments, _ = self.asr.transcribe(audio, language=lang, beam_size=3 if chunk.final else 1,
                                          condition_on_previous_text=False, vad_filter=True)
        text = " ".join(s.text.strip() for s in segments).strip()
        return lang, text, scores, reason

    def translate(self, text, source, target):
        tokenizer = self.tokenizer
        tokenizer.src_lang = CODES[source]
        tokens = tokenizer.convert_ids_to_tokens(tokenizer.encode(text))
        result = self.mt.translate_batch([tokens], target_prefix=[[CODES[target]]], beam_size=2)
        ids = tokenizer.convert_tokens_to_ids(result[0].hypotheses[0])
        return tokenizer.decode(ids, skip_special_tokens=True).strip()


# Four scripted speech chunks with a pause inside the first language turn.
DEMO = [
    ("it", {"it": "Controlliamo le date della consegna.", "en": "Let's check the delivery dates.",
            "vi": "Chúng ta hãy kiểm tra ngày giao hàng."}),
    ("it", {"it": "Possiamo spedire giovedì.", "en": "We can ship on Thursday.",
            "vi": "Chúng ta có thể giao hàng vào thứ Năm."}),
    ("vi", {"vi": "Tôi sẽ xác nhận trước thứ Tư.", "en": "I will confirm before Wednesday.",
            "it": "Confermerò entro mercoledì."}),
    ("it", {"it": "Grazie, aggiorno il calendario.", "en": "Thank you, I'll update the calendar.",
            "vi": "Cảm ơn, tôi sẽ cập nhật lịch."}),
]


class DemoModels:
    def recognize(self, chunk, options, previous):
        index = min(len(DEMO) - 1, (chunk.start + RATE // 2) // (4 * RATE))
        source, self.phrases = DEMO[index]
        self.fraction = 1 if chunk.final else min(1, len(chunk.pcm) / (2 * RATE * 3))
        scores = {lang: 0.98 if lang == source else 0.01 for lang in options.allowed}
        lang, reason = choose_language(scores, options.allowed, previous, options.lock)
        return lang, self.partial(lang), scores, reason

    def partial(self, lang):
        words = self.phrases[lang].split()
        return " ".join(words[:max(1, round(len(words) * self.fraction))])

    def translate(self, text, source, target):
        return self.partial(target)
