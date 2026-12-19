"""The `Reranker` adapter that runs a Qwen3-Reranker model on this machine."""

import asyncio
import threading
from collections.abc import Sequence
from typing import Any

DEFAULT_MODEL = "Qwen/Qwen3-Reranker-0.6B"

DEFAULT_TASK = (
    "Given a GitHub issue or pull request, judge whether this other issue or pull request "
    "is related (duplicate, same bug, same feature, or a fix for it)"
)
"""The instruction that the model reads with each pair."""

SEARCH_TASK = (
    "Given a search query, judge whether this GitHub issue or pull request is what the "
    "person looks for"
)
"""The instruction for a typed search phrase (not an item) as the query."""

MAX_DOCUMENT_TOKENS = 1024
"""Tokens. A longer document is cut. The instruction and the query are never cut."""

PREFIX = (
    "<|im_start|>system\n"
    "Judge whether the Document meets the requirements based on the Query and the Instruct "
    'provided. Note that the answer can only be "yes" or "no".<|im_end|>\n'
    "<|im_start|>user\n"
)
SUFFIX = "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"
"""The chat format of the model. The model then answers with the token `yes` or `no`."""


class RerankerQwen3Adapter:
    """Scores (query, document) pairs with a Qwen3-Reranker model.

    The model reads each pair and answers `yes` or `no`. The score is the probability of `yes`,
    from a softmax over the two logits of the next token.

    The model loads on the first call, as in `EmbedderQwen3Adapter`. The inference blocks, so it
    runs in a thread. One lock allows only one batch at a time.

    This adapter needs the `embedding` extra: `uv sync --extra embedding`.
    """

    def __init__(
        self,
        model_name: str = DEFAULT_MODEL,
        *,
        device: str | None = None,
        batch_size: int = 8,
        task: str = DEFAULT_TASK,
    ) -> None:
        """Set up the adapter. The `device` is `cuda`, `mps` or `cpu`; None picks the best one."""
        self._model_name = model_name
        self._device = device
        self._batch_size = batch_size
        self._task = task
        self._loaded: tuple[Any, Any, int, int] | None = None
        # A thread lock: many worker threads can share one adapter (see the embedder).
        self._lock = threading.RLock()

    async def score(self, query: str, documents: Sequence[str]) -> list[float]:
        """Score each document for the query."""
        if not documents:
            return []
        return await asyncio.to_thread(self._score, query, list(documents))

    def _score(self, query: str, documents: list[str]) -> list[float]:
        with self._lock:
            scores: list[float] = []
            for start in range(0, len(documents), self._batch_size):
                batch = documents[start : start + self._batch_size]
                scores.extend(self._score_batch(query, batch))
            return scores

    def _score_batch(self, query: str, documents: list[str]) -> list[float]:
        import torch  # pyright: ignore[reportMissingImports]

        model, tokenizer, no_id, yes_id = self._load()
        rows = token_rows(tokenizer, self._task, query, documents)
        inputs = tokenizer.pad({"input_ids": rows}, padding=True, return_tensors="pt").to(
            model.device
        )
        with torch.inference_mode():
            # Only the last position is needed. Without `logits_to_keep`, the model makes the
            # logits of the whole vocabulary for each token: gigabytes for a long document.
            logits = model(**inputs, logits_to_keep=1).logits[:, -1, :]
        pair = torch.stack([logits[:, no_id], logits[:, yes_id]], dim=1)
        return torch.softmax(pair.float(), dim=1)[:, 1].tolist()

    def _load(self) -> tuple[Any, Any, int, int]:
        if self._loaded is None:
            try:
                import torch  # pyright: ignore[reportMissingImports]
                from transformers import AutoModelForCausalLM, AutoTokenizer  # pyright: ignore[reportMissingImports]
            except ImportError as error:
                raise RuntimeError(
                    "The reranker needs the `embedding` extra. Run: uv sync --extra embedding"
                ) from error
            tokenizer: Any = AutoTokenizer.from_pretrained(self._model_name, padding_side="left")
            model: Any = AutoModelForCausalLM.from_pretrained(self._model_name, dtype=torch.float32)
            model.to(self._device or _best_device(torch))
            model.eval()
            no_id = int(tokenizer.convert_tokens_to_ids("no"))
            yes_id = int(tokenizer.convert_tokens_to_ids("yes"))
            self._loaded = (model, tokenizer, no_id, yes_id)
        return self._loaded


def token_rows(tokenizer: Any, task: str, query: str, documents: Sequence[str]) -> list[list[int]]:
    """Give the token IDs of the prompt of each (query, document) pair."""
    head_ids = tokenizer.encode(PREFIX, add_special_tokens=False) + tokenizer.encode(
        f"<Instruct>: {task}\n<Query>: {query}\n", add_special_tokens=False
    )
    suffix_ids = tokenizer.encode(SUFFIX, add_special_tokens=False)
    rows = []
    for document in documents:
        # Cut the document only, so that the instruction, the query and the end of the prompt
        # always stay.
        document_ids = tokenizer.encode(
            f"<Document>: {document}",
            add_special_tokens=False,
            truncation=True,
            max_length=MAX_DOCUMENT_TOKENS,
        )
        rows.append(head_ids + document_ids + suffix_ids)
    return rows


def _best_device(torch: Any) -> str:
    if torch.cuda.is_available():
        return "cuda"
    if torch.backends.mps.is_available():
        return "mps"
    return "cpu"
