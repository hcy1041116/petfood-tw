"""Cross-encoder reranking for system E: bge-reranker-v2-m3, int8 ONNX, on the CPU.

Chosen in docs/research/2026-12-23-retrieval-eval.md §2: Apache-2.0, multilingual, the
best Chinese reranking score of the candidates that allow commercial use, and an int8
ONNX build (0.57 GB) that fastembed runs without PyTorch. The model is downloaded once
into data/models.
"""

from __future__ import annotations

import os
from pathlib import Path

# The Hugging Face "xet" download stalled at 17 MB on 2026-12-24; plain HTTP worked.
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

MODEL = "BAAI/bge-reranker-v2-m3-int8"
CACHE = Path(__file__).resolve().parents[2] / "data" / "models"

_model = None


def _load():
    global _model
    if _model is None:
        from fastembed.rerank.cross_encoder import TextCrossEncoder

        _model = TextCrossEncoder(MODEL, cache_dir=str(CACHE))
    return _model


def scores(query: str, texts: list[str]) -> list[float]:
    """One relevance score per text, in the order given (higher is more relevant)."""
    if not texts:
        return []
    return [float(s) for s in _load().rerank(query, texts)]
