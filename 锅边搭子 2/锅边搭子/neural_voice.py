"""用本机 Kokoro 中文模型把聊天回复合成为单声道 WAV。"""

from functools import lru_cache
from io import BytesIO
from pathlib import Path
import re
from threading import Lock
import wave


MODEL_DIR = Path(__file__).resolve().parent / "models" / "kokoro-multi-lang-v1_1"
DEFAULT_SPEAKER = 3   # zf_001，普通话女声
SECOND_SPEAKER = 58  # zm_009，普通话男声
_LOCK = Lock()


class VoiceError(Exception):
    """可以直接显示在聊天页的合成错误。"""


@lru_cache(maxsize=1)
def _load(directory):
    import sherpa_onnx

    assets = ("model.onnx", "voices.bin", "tokens.txt", "lexicon-zh.txt", "lexicon-us-en.txt",
              "date-zh.fst", "number-zh.fst", "phone-zh.fst")
    if any(not (directory / filename).is_file() for filename in assets):
        raise VoiceError("中文声音模型缺少文件，请检查项目里的 models 文件夹。")
    lexicons = ",".join(str(directory / name) for name in ("lexicon-us-en.txt", "lexicon-zh.txt"))
    rules = ",".join(str(directory / name) for name in ("phone-zh.fst", "date-zh.fst", "number-zh.fst"))
    kokoro = sherpa_onnx.OfflineTtsKokoroModelConfig(
        model=str(directory / "model.onnx"), voices=str(directory / "voices.bin"),
        tokens=str(directory / "tokens.txt"), lexicon=lexicons,
    )
    config = sherpa_onnx.OfflineTtsConfig(
        model=sherpa_onnx.OfflineTtsModelConfig(kokoro=kokoro, num_threads=3),
        rule_fsts=rules, max_num_sentences=1,
    )
    if not config.validate():
        raise VoiceError("中文声音模型配置无法读取，请检查项目里的模型文件。")
    return sherpa_onnx.OfflineTts(config)


def _phrases(text):
    # 去掉链接地址与 Markdown 标记，让朗读保留菜单、食材和具体用量。
    text = re.sub(r"\[([^\]]+)\]\(https?://[^)]+\)", r"\1", text)
    text = re.sub(r"(?m)^\s*(?:#{1,6}\s+|[-*+]\s+|>\s*)", "", text)
    text = re.sub(r"[*_`]+", "", text)
    for sentence in re.split(r"(?<=[。！？!?])|\n+", text):
        sentence = sentence.strip()
        while sentence:
            # 单次输入限制在短句长度，避免长回复超出模型的音素窗口。
            cut = min(len(sentence), 64)
            if len(sentence) > cut:
                boundaries = list(re.finditer(r"[，,、；;：:。！？!?\s]", sentence[:cut]))
                if boundaries and boundaries[-1].end() > 16:
                    cut = boundaries[-1].end()
            part, sentence = sentence[:cut].strip(), sentence[cut:].strip()
            if re.search(r"[^\W_]", part):
                yield part


def synthesize(text: str, speaker_id: int = DEFAULT_SPEAKER, *, model_dir=MODEL_DIR) -> bytes:
    """返回整段回复的 16 位 PCM WAV。多个页面共用一个本地推理实例。"""
    if not isinstance(text, str) or not text.strip():
        raise VoiceError("没有可以朗读的文字。")
    if speaker_id not in (DEFAULT_SPEAKER, SECOND_SPEAKER):
        raise VoiceError("请选择列表中的中文声音。")
    try:
        import numpy as np

        with _LOCK:
            engine = _load(Path(model_dir).resolve())
            output = BytesIO()
            with wave.open(output, "wb") as wav:
                wav.setparams((1, 2, engine.sample_rate, 0, "NONE", "not compressed"))
                for phrase in _phrases(text):
                    audio = engine.generate(phrase, sid=speaker_id, speed=1.0)
                    samples = np.asarray(audio.samples, dtype=np.float32)
                    if not samples.size or not np.isfinite(samples).all() or audio.sample_rate != engine.sample_rate:
                        raise VoiceError("这句话的声音没有生成完整，可以再试一次。")
                    pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2")
                    wav.writeframes(pcm.tobytes())
                if not wav.getnframes():
                    raise VoiceError("这段回复没有可朗读的文字。")
            return output.getvalue()
    except VoiceError:
        raise
    except ImportError as error:
        raise VoiceError("缺少本地语音合成组件，请安装项目的 requirements.txt。") from error
    except (OSError, ValueError, RuntimeError) as error:
        raise VoiceError("这次声音没有合成成功，可以再试一次。") from error
