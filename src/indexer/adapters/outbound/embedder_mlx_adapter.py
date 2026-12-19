"""The `Embedder` adapter that runs a Qwen3-Embedding model with MLX, on Apple hardware."""

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from indexer.adapters.outbound import mlx_runtime
from indexer.adapters.outbound.embedder_qwen3_adapter import (
    DEFAULT_MODEL,
    MAX_SEQUENCE_LENGTH,
    QUERY_TASK,
)
from indexer.adapters.outbound.reranker_mlx_adapter import pad_right


class EmbedderMlxAdapter:
    """Embeds texts like `EmbedderQwen3Adapter`, with MLX in `float16`.

    The vectors are comparable with those of the PyTorch adapter, for the same model. The model
    loads on the first call. All the work runs on the MLX thread.

    This adapter needs the `embedding` extra on a Mac with an Apple chip.
    """

    def __init__(
        self,
        model_name: str = DEFAULT_MODEL,
        *,
        batch_size: int = 16,
        query_task: str = QUERY_TASK,
    ) -> None:
        self._model_name = model_name
        self._batch_size = batch_size
        self._query_prompt = f"Instruct: {query_task}\nQuery:"
        self._loaded: tuple[Any, Any, int] | None = None

    @property
    def dimensions(self) -> int:
        """The length of each vector. This loads the model if it is not loaded."""
        return mlx_runtime.run_and_wait(self._load)[2]

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed documents, without an instruction."""
        return await self._embed(texts, prompt="")

    async def embed_queries(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed queries, with the instruction in front of each one."""
        return await self._embed(texts, prompt=self._query_prompt)

    async def _embed(self, texts: Sequence[str], *, prompt: str) -> list[list[float]]:
        if not texts:
            return []
        return await mlx_runtime.run(self._encode, [prompt + text for text in texts])

    def _encode(self, texts: list[str]) -> list[list[float]]:
        import mlx.core as mx  # pyright: ignore[reportMissingImports]

        model, tokenizer, _ = self._load()
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            rows = tokenizer(
                texts[start : start + self._batch_size],
                truncation=True,
                max_length=MAX_SEQUENCE_LENGTH,
            )["input_ids"]
            padded, last = pad_right(rows, tokenizer.pad_token_id)
            hidden = model(mx.array(padded))
            # The vector of a text is the state of its last token, with a length of 1.
            pooled = hidden[mx.arange(len(rows)), mx.array(last)].astype(mx.float32)
            pooled = pooled / mx.linalg.norm(pooled, axis=1, keepdims=True)
            vectors.extend(pooled.tolist())
        mx.clear_cache()
        return vectors

    def _load(self) -> tuple[Any, Any, int]:
        if self._loaded is None:
            try:
                import mlx.core as mx  # pyright: ignore[reportMissingImports]
                from huggingface_hub import snapshot_download  # pyright: ignore[reportMissingImports]
                from mlx_lm.models.qwen3 import (  # pyright: ignore[reportMissingImports]
                    ModelArgs,
                    Qwen3Model,
                )
                from transformers import AutoTokenizer  # pyright: ignore[reportMissingImports]
            except ImportError as error:
                raise RuntimeError(
                    "The MLX embedder needs the `embedding` extra on a Mac with an Apple chip. "
                    "Run: uv sync --extra embedding"
                ) from error
            # `mlx_lm.load` expects the weight names of a model that writes text, so the model
            # is built here.
            folder = Path(
                snapshot_download(self._model_name, allow_patterns=["*.json", "*.safetensors"])
            )
            config = json.loads((folder / "config.json").read_text())
            model: Any = Qwen3Model(ModelArgs.from_dict(config))
            load_file: Any = mx.load
            weights = [
                (name, value.astype(mx.float16))
                for file in sorted(folder.glob("*.safetensors"))
                for name, value in load_file(str(file)).items()
            ]
            model.load_weights(weights)
            model.eval()
            mx.eval(model.parameters())
            tokenizer: Any = AutoTokenizer.from_pretrained(self._model_name)
            self._loaded = (model, tokenizer, int(config["hidden_size"]))
        return self._loaded
