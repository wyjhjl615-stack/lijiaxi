"""本机菜谱向量索引：用固定版本的中文 BGE 编码，并在磁盘复用卡片向量。"""

from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from zipfile import BadZipFile

import numpy as np


MODEL_DIR = Path(__file__).resolve().parent / "models" / "bge-small-zh-v1.5"
MODEL_REVISION = "7999e1d3359715c523056ef9478215996d62a620"
INDEX_DIR = Path(__file__).resolve().parent / "菜谱索引"
DIMENSIONS = 512
QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："
_INDEX_LOCK = Lock()
_MODEL_LOCK = Lock()


@lru_cache(maxsize=1)
def _model():
    from transformers import AutoModel, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(MODEL_DIR, local_files_only=True)
    model = AutoModel.from_pretrained(MODEL_DIR, local_files_only=True, use_safetensors=True).eval()
    return tokenizer, model


def _encode(texts):
    try:
        import torch
        with _MODEL_LOCK, torch.inference_mode():
            tokenizer, model = _model()
            batches = []
            for start in range(0, len(texts), 12):
                tokens = tokenizer(texts[start:start + 12], padding=True, truncation=True,
                                   max_length=512, return_tensors="pt")
                cls = model(**tokens).last_hidden_state[:, 0]
                batches.append(torch.nn.functional.normalize(cls, dim=1).cpu().numpy())
            return np.concatenate(batches)
    except (ImportError, OSError, ValueError, RuntimeError) as error:
        raise ValueError("无法使用本机菜谱向量模型。请检查项目的 models/bge-small-zh-v1.5 文件夹是否完整。") from error


def query_vector(text):
    return _encode([QUERY_PREFIX + text])[0]


def index_path(folder, default_folder):
    if folder.resolve() == default_folder.resolve():
        return INDEX_DIR / "默认做菜卡.npz"
    folder_id = sha256(os.fsencode(folder.resolve())).hexdigest()
    return INDEX_DIR / f"自选-{folder_id}.npz"


def fingerprint(sources, texts):
    data = json.dumps(["bge-cls-v1", MODEL_REVISION, sources, texts], ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")
    return sha256(data).hexdigest()


def read_index(path, signature, rows):
    try:
        with np.load(path, allow_pickle=False) as archive:
            if archive["signature"].item() != signature:
                return None
            vectors = archive["vectors"]
        if vectors.shape == (rows, DIMENSIONS) and vectors.dtype == np.float32 and np.isfinite(vectors).all():
            return vectors
    except (OSError, EOFError, ValueError, TypeError, KeyError, BadZipFile):
        pass
    return None


def indexed_vectors(path, sources, texts, *, rebuild=False):
    signature = fingerprint(sources, texts)
    with _INDEX_LOCK:
        if not rebuild:
            vectors = read_index(path, signature, len(texts))
            if vectors is not None:
                return vectors
        vectors = _encode(texts)
        temporary = None
        try:
            path.parent.mkdir(exist_ok=True)
            with NamedTemporaryFile(dir=path.parent, suffix=".npz", delete=False) as stream:
                temporary = Path(stream.name)
                np.savez_compressed(stream, signature=signature, sources=sources, vectors=vectors)
            os.replace(temporary, path)
        except OSError as error:
            raise ValueError("无法保存菜谱索引，请检查项目文件夹的写入权限和磁盘空间。") from error
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return vectors
