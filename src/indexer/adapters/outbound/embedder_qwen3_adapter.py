"""The `Embedder` adapter that runs a Qwen3-Embedding model on this machine."""

import asyncio
import threading
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer  # pyright: ignore[reportMissingImports]

DEFAULT_MODEL = "Qwen/Qwen3-Embedding-0.6B"
"""The model with 1024 dimensions. The 4B model (2560 dimensions) is for later."""

QUERY_TASK = "Given a search query, retrieve relevant GitHub pull requests"
"""The instruction that Qwen3-Embedding needs before a query. A document has none."""

MAX_SEQUENCE_LENGTH = 1024
"""Tokens. A longer text is cut. This limit keeps the memory low."""


class EmbedderQwen3Adapter:
    """Embeds texts with `sentence-transformers` and a Qwen3-Embedding model.

    The model loads on the first call, not when the object is made, so the application can start
    fast and the tests that never embed do not pay for it. The inference blocks, so it runs in
    a thread and does not block the event loop. One lock allows only one batch at a time.

    This adapter needs the `embedding` extra: `uv sync --extra embedding`.
    """

    def __init__(
        self,
        model_name: str = DEFAULT_MODEL,
        *,
        device: str | None = None,
        batch_size: int = 16,
        query_task: str = QUERY_TASK,
    ) -> None:
        """Set up the adapter. The `device` is `cuda`, `mps` or `cpu`; None picks the best one."""
        self._model_name = model_name
        self._device = device
        self._batch_size = batch_size
        self._query_prompt = f"Instruct: {query_task}\nQuery:"
        self._model: SentenceTransformer | None = None
        # A thread lock, not an asyncio lock: many worker threads, each with its own event loop,
        # can share one adapter, and the model is loaded and used by one thread at a time.
        self._lock = threading.RLock()

    @property
    def dimensions(self) -> int:
        """The length of each vector. This loads the model if it is not loaded."""
        dimensions = self._load().get_embedding_dimension()
        if dimensions is None:
            raise RuntimeError(f"The model {self._model_name} does not say its dimensions.")
        return dimensions

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed documents, without an instruction."""
        return await self._embed(texts, prompt=None)

    async def embed_queries(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed queries, with the instruction in front of each one."""
        return await self._embed(texts, prompt=self._query_prompt)

    async def _embed(self, texts: Sequence[str], *, prompt: str | None) -> list[list[float]]:
        if not texts:
            return []
        return await asyncio.to_thread(self._encode, list(texts), prompt)

    def _encode(self, texts: list[str], prompt: str | None) -> list[list[float]]:
        with self._lock:
            vectors: Any = self._load().encode(
                texts,
                prompt=prompt,
                batch_size=self._batch_size,
                normalize_embeddings=True,
                convert_to_numpy=True,
                show_progress_bar=False,
            )
        return vectors.tolist()

    def _load(self) -> SentenceTransformer:
        with self._lock:
            return self._load_locked()

    def _load_locked(self) -> SentenceTransformer:
        if self._model is None:
            try:
                from sentence_transformers import SentenceTransformer  # pyright: ignore[reportMissingImports]
            except ImportError as error:
                raise RuntimeError(
                    "The embedder needs the `embedding` extra. Run: uv sync --extra embedding"
                ) from error
            model = SentenceTransformer(
                self._model_name,
                device=self._device,
                model_kwargs={"dtype": "float32"},
            )
            model.max_seq_length = MAX_SEQUENCE_LENGTH
            self._model = model
        return self._model
