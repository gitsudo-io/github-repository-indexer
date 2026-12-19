"""Picks the adapters that run the models on this machine.

The `INDEXER_MODEL_BACKEND` setting chooses `mlx` or `torch`. The default, `auto`, uses MLX when
it is installed (a Mac with an Apple chip), and PyTorch if not.
"""

from importlib.util import find_spec

from indexer.adapters.outbound.embedder_mlx_adapter import EmbedderMlxAdapter
from indexer.adapters.outbound.embedder_qwen3_adapter import EmbedderQwen3Adapter
from indexer.adapters.outbound.reranker_mlx_adapter import RerankerMlxAdapter
from indexer.adapters.outbound.reranker_qwen3_adapter import DEFAULT_TASK, RerankerQwen3Adapter
from indexer.config import ModelBackend, get_settings
from indexer.ports.embedder import Embedder
from indexer.ports.reranker import Reranker


def resolve_backend(backend: ModelBackend | None = None) -> ModelBackend:
    """Give `mlx` or `torch`. With no `backend`, read the setting."""
    backend = backend or get_settings().model_backend
    if backend != "auto":
        return backend
    return "mlx" if find_spec("mlx_lm") is not None else "torch"


def make_embedder(backend: ModelBackend | None = None) -> Embedder:
    """Make the embedder. It loads its model on the first use."""
    if resolve_backend(backend) == "mlx":
        return EmbedderMlxAdapter()
    return EmbedderQwen3Adapter()


def make_reranker(*, task: str = DEFAULT_TASK, backend: ModelBackend | None = None) -> Reranker:
    """Make a reranker with a task. It loads its model on the first use."""
    if resolve_backend(backend) == "mlx":
        return RerankerMlxAdapter(task=task)
    return RerankerQwen3Adapter(task=task)
