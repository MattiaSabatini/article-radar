"""Local embeddings with sentence-transformers (runs on CPU)."""
import os
from pathlib import Path

import numpy as np

_model = None
_model_name = None


class LocalModelUnavailable(RuntimeError):
    """The configured model cannot be loaded from the local cache."""


def _local_model(model_name: str):
    # Resolve a cached snapshot to a local path so the loader never checks the Hub for updates.
    try:
        folder = Path(model_name).expanduser()
        if not folder.is_dir():
            from huggingface_hub import snapshot_download

            repo = model_name if "/" in model_name else f"sentence-transformers/{model_name}"
            folder = Path(snapshot_download(repo, local_files_only=True,
                                            cache_dir=os.getenv("SENTENCE_TRANSFORMERS_HOME")))
        from sentence_transformers import SentenceTransformer

        return SentenceTransformer(str(folder.resolve()), local_files_only=True)
    except (OSError, ValueError) as exc:
        raise LocalModelUnavailable(
            "The ranking model is unavailable locally. Run Fetch new when you are online."
        ) from exc


def encode(texts: list[str], model_name: str, *, local_only: bool = False) -> np.ndarray:
    global _model, _model_name
    if _model is None or _model_name != model_name:
        if local_only:
            _model = _local_model(model_name)
        else:
            from sentence_transformers import SentenceTransformer

            _model = SentenceTransformer(model_name)
        _model_name = model_name
    return _model.encode(
        texts, batch_size=32, normalize_embeddings=True, show_progress_bar=False
    ).astype(np.float32)
