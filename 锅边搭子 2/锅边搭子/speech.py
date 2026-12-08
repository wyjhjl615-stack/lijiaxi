"""录音留在这台电脑。首次转写时才下载 Whisper 模型。"""

from functools import lru_cache
from io import BytesIO
from pathlib import Path
from threading import Lock
import wave


MODEL_ID = "openai/whisper-tiny"
REVISION = "169d4a4341b33bc18d8881c4b69c2e104e1cc0af"
MODEL_DIR = Path(__file__).resolve().parent / "models" / "whisper-tiny"
MODEL_FILES = (
    "model.safetensors", "config.json", "generation_config.json", "preprocessor_config.json",
    "tokenizer.json", "tokenizer_config.json", "merges.txt", "vocab.json",
    "added_tokens.json", "special_tokens_map.json", "normalizer.json",
)
MODEL_LOCK = Lock()


class SpeechError(Exception):
    """可在聊天网页上显示的录音或模型错误。"""


def _read_audio(data):
    import numpy as np

    if not isinstance(data, bytes) or not data:
        raise SpeechError("请先录一段话。")
    if len(data) > 12_000_000:
        raise SpeechError("录音太大，请把每段话控制在 30 秒内。")
    try:
        with wave.open(BytesIO(data), "rb") as audio:
            channels = audio.getnchannels()
            rate = audio.getframerate()
            frames = audio.getnframes()
            if audio.getcomptype() != "NONE" or audio.getsampwidth() != 2 or channels not in (1, 2):
                raise SpeechError("请用网页里的麦克风重新录制，录音需要使用 16 位 PCM WAV 格式。")
            if not 8_000 <= rate <= 96_000:
                raise SpeechError("录音采样率不受支持，请使用网页里的麦克风。")
            if frames > 30 * rate:
                raise SpeechError("每次最多转写 30 秒，请把这段话分开录。")
            if frames < rate / 4:
                raise SpeechError("这段录音太短，请按下麦克风后说一句完整的话。")
            raw = audio.readframes(frames)
    except (wave.Error, OSError, EOFError, ValueError):
        raise SpeechError("无法读取这段录音，请重新录制。") from None
    if len(raw) != frames * channels * 2:
        raise SpeechError("这段录音不完整，请重新录制。")
    pcm = np.frombuffer(raw, dtype="<i2")
    if np.mean((pcm <= -32767) | (pcm >= 32766)) > 0.25:
        raise SpeechError("录音音量过大，声音已经失真。请离麦克风远一点重录。")
    samples = pcm.astype(np.float32) / 32768.0
    if channels == 2:
        samples = samples.reshape(-1, 2).mean(axis=1)
    if np.std(samples) < 0.0003:
        raise SpeechError("录音几乎没有声音。请检查麦克风并靠近一点重录。")
    if rate != 16_000:
        positions = np.arange(round(frames * 16_000 / rate)) * rate / 16_000
        samples = np.interp(positions, np.arange(frames), samples).astype(np.float32)
    return samples


def _model_path():
    if MODEL_DIR.is_dir():
        return MODEL_DIR
    from huggingface_hub import snapshot_download
    from huggingface_hub.errors import LocalEntryNotFoundError

    options = dict(repo_id=MODEL_ID, revision=REVISION, allow_patterns=list(MODEL_FILES))
    try:
        cached = Path(snapshot_download(**options, local_files_only=True))
    except LocalEntryNotFoundError:
        cached = None
    if cached is not None and all((cached / name).is_file() for name in MODEL_FILES):
        return cached
    return Path(snapshot_download(**options))


@lru_cache(maxsize=1)
def _load():
    from transformers import WhisperForConditionalGeneration, WhisperProcessor

    path = _model_path()
    processor = WhisperProcessor.from_pretrained(path, local_files_only=True)
    model = WhisperForConditionalGeneration.from_pretrained(
        path, local_files_only=True, use_safetensors=True,
    ).eval()
    return processor, model


def transcribe(wav_bytes: bytes) -> str:
    """把最多 30 秒的中文语音转为草稿，发送前仍可校对。"""
    try:
        samples = _read_audio(wav_bytes)
    except ImportError:
        raise SpeechError("请用启动网页的 Python 安装 requirements.txt 里的依赖。") from None
    with MODEL_LOCK:
        try:
            import torch
            processor, model = _load()
        except ImportError:
            raise SpeechError("本机缺少语音识别组件，请安装项目的 requirements.txt。") from None
        except Exception:
            raise SpeechError("Whisper 模型未能加载。首次使用需联网下载约 151 MB 权重，也可以先打字聊天。") from None
        try:
            inputs = processor.feature_extractor(
                samples, sampling_rate=16_000, return_attention_mask=True, return_tensors="pt",
            )
            with torch.inference_mode():
                predicted_ids = model.generate(
                    **inputs, language="zh", task="transcribe", do_sample=False, max_new_tokens=200,
                )
            text = processor.batch_decode(predicted_ids, skip_special_tokens=True)[0].strip()
        except Exception:
            raise SpeechError("这次语音转写没有完成，请重录一句短话，或用文字发送。") from None
    if not text:
        raise SpeechError("没有识别出文字，请重录一次。")
    return text
