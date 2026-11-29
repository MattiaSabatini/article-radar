"""Local embeddings with sentence-transformers (runs on CPU)."""
import numpy as np

_model = None
_model_name = None


def encode(texts: list[str], model_name: str) -> np.ndarray:
    global _model, _model_name
    if _model is None or _model_name != model_name:
        from sentence_transformers import SentenceTransformer

        _model = SentenceTransformer(model_name)
        _model_name = model_name
    return _model.encode(
        texts, batch_size=32, normalize_embeddings=True, show_progress_bar=False
    ).astype(np.float32)
