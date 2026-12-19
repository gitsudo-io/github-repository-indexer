"""The `Reranker` adapter that runs a Qwen3-Reranker model with MLX, on Apple hardware."""

from collections.abc import Sequence
from typing import Any

from indexer.adapters.outbound import mlx_runtime
from indexer.adapters.outbound.reranker_qwen3_adapter import (
    DEFAULT_MODEL,
    DEFAULT_TASK,
    token_rows,
)


def pad_right(rows: Sequence[list[int]], pad_id: int) -> tuple[list[list[int]], list[int]]:
    """Pad the rows to one length, at the end. Give also the last real position of each row.

    The model reads from left to right only, so padding at the end cannot change what it says at
    an earlier position. No attention mask is needed.
    """
    width = max(len(row) for row in rows)
    padded = [row + [pad_id] * (width - len(row)) for row in rows]
    return padded, [len(row) - 1 for row in rows]


class RerankerMlxAdapter:
    """Scores (query, document) pairs like `RerankerQwen3Adapter`, with MLX in `float16`.

    The model loads on the first call. All the work runs on the MLX thread.

    This adapter needs the `embedding` extra on a Mac with an Apple chip.
    """

    def __init__(
        self,
        model_name: str = DEFAULT_MODEL,
        *,
        batch_size: int = 8,
        task: str = DEFAULT_TASK,
    ) -> None:
        self._model_name = model_name
        self._batch_size = batch_size
        self._task = task
        self._loaded: tuple[Any, Any, int, int] | None = None

    async def score(self, query: str, documents: Sequence[str]) -> list[float]:
        """Score each document for the query."""
        if not documents:
            return []
        return await mlx_runtime.run(self._score, query, list(documents))

    def _score(self, query: str, documents: list[str]) -> list[float]:
        import mlx.core as mx  # pyright: ignore[reportMissingImports]

        _, tokenizer, _, _ = self._load()
        rows = token_rows(tokenizer, self._task, query, documents)
        scores: list[float] = []
        for start in range(0, len(rows), self._batch_size):
            scores.extend(self._score_batch(rows[start : start + self._batch_size]))
        mx.clear_cache()
        return scores

    def _score_batch(self, rows: list[list[int]]) -> list[float]:
        import mlx.core as mx  # pyright: ignore[reportMissingImports]

        model, tokenizer, no_id, yes_id = self._load()
        padded, last = pad_right(rows, tokenizer.pad_token_id)
        hidden = model.model(mx.array(padded))
        # Only the last position is needed, not the logits of each token.
        hidden = hidden[mx.arange(len(rows)), mx.array(last)]
        if model.args.tie_word_embeddings:
            logits = model.model.embed_tokens.as_linear(hidden)
        else:
            logits = model.lm_head(hidden)
        pair = logits[:, mx.array([no_id, yes_id])].astype(mx.float32)
        scores: Any = mx.softmax(pair, axis=1, precise=True)[:, 1].tolist()
        return scores

    def _load(self) -> tuple[Any, Any, int, int]:
        if self._loaded is None:
            try:
                import mlx.core as mx  # pyright: ignore[reportMissingImports]
                from mlx.utils import tree_map  # pyright: ignore[reportMissingImports]
                from mlx_lm import load  # pyright: ignore[reportMissingImports]
                from transformers import AutoTokenizer  # pyright: ignore[reportMissingImports]
            except ImportError as error:
                raise RuntimeError(
                    "The MLX reranker needs the `embedding` extra on a Mac with an Apple chip. "
                    "Run: uv sync --extra embedding"
                ) from error
            model: Any = load(self._model_name)[0]

            def to_float16(array: Any) -> Any:
                return (
                    array.astype(mx.float16) if mx.issubdtype(array.dtype, mx.floating) else array
                )

            model.update(tree_map(to_float16, model.parameters()))
            mx.eval(model.parameters())
            tokenizer: Any = AutoTokenizer.from_pretrained(self._model_name)
            no_id = int(tokenizer.convert_tokens_to_ids("no"))
            yes_id = int(tokenizer.convert_tokens_to_ids("yes"))
            self._loaded = (model, tokenizer, no_id, yes_id)
        return self._loaded
