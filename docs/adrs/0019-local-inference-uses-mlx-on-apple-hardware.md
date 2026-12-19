# 0019. Local inference uses MLX on Apple hardware

- Status: Accepted
- Date: 2026-12-19

## Context

The embedder and the reranker ran with PyTorch in `float32`. The service runs on one laptop with an Apple chip, and most of the time of a related list is the reranker. On one typical query with 20 documents, the reranker took 5.65 s with PyTorch in `float32`, 1.64 s with MLX in `float32` and 1.23 s with MLX in `float16`. The scores were almost the same.

A later production service is expected to run in the cloud and to use a model service there, behind the same ports.

## Decision

- The ports `Embedder` and `Reranker` each get an MLX adapter. The models do not change. The MLX adapters use `float16`.
- `INDEXER_MODEL_BACKEND` chooses `mlx`, `torch` or `auto`. `auto`, the default, uses MLX when it is installed, and PyTorch if not.
- The PyTorch adapters stay, for other machines.
- All MLX work runs on one thread, because an MLX GPU stream belongs to the thread that made it.

## Consequences

- The reranker is several times faster on an Apple chip.
- The vectors of the two embedders are comparable: for 100 items, the lowest cosine similarity between them was 0.999993. The stored vectors stay, and no item needs a new embedding.
- There are two adapters for each model, and the MLX ones run only on Apple hardware. A change of model must be made in both.
- The MLX embedder builds its model from the weight files itself, so a change in `mlx-lm` can break it. The slow tests show this.
