"""The choice of the model adapters, and the padding of the MLX adapters. No model loads."""

import pytest

from indexer.adapters.outbound import models
from indexer.adapters.outbound.embedder_mlx_adapter import EmbedderMlxAdapter
from indexer.adapters.outbound.embedder_qwen3_adapter import EmbedderQwen3Adapter
from indexer.adapters.outbound.reranker_mlx_adapter import RerankerMlxAdapter, pad_right
from indexer.adapters.outbound.reranker_qwen3_adapter import RerankerQwen3Adapter
from indexer.config import get_settings


@pytest.mark.parametrize(("installed", "expected"), [(object(), "mlx"), (None, "torch")])
def test_auto_uses_mlx_when_it_is_installed(
    monkeypatch: pytest.MonkeyPatch, installed: object, expected: str
) -> None:
    def find_spec(name: str) -> object:
        return installed

    monkeypatch.setattr(models, "find_spec", find_spec)
    assert models.resolve_backend("auto") == expected


def test_the_setting_chooses_the_adapters(monkeypatch: pytest.MonkeyPatch) -> None:
    for backend, embedder, reranker in (
        ("mlx", EmbedderMlxAdapter, RerankerMlxAdapter),
        ("torch", EmbedderQwen3Adapter, RerankerQwen3Adapter),
    ):
        monkeypatch.setenv("INDEXER_MODEL_BACKEND", backend)
        get_settings.cache_clear()
        assert isinstance(models.make_embedder(), embedder)
        assert isinstance(models.make_reranker(), reranker)
    get_settings.cache_clear()


def test_padding_is_at_the_end() -> None:
    padded, last = pad_right([[1, 2, 3], [4]], 0)
    assert padded == [[1, 2, 3], [4, 0, 0]]
    assert last == [2, 0]
