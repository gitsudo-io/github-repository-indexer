# GitHub repository indexer

A prototype service that receives GitHub webhooks and indexes issues and pull requests for
lexical (BM25) and semantic (dense vector) search, behind its own API.

It is at an early stage: today it is a FastAPI skeleton with health endpoints.

## Quick start

```sh
uv sync
uv run uvicorn indexer.app:app --reload --port 8080
curl http://127.0.0.1:8080/healthz
```

See [docs/development.md](docs/development.md) for the tools, setup and commands.

## License

[GNU Affero General Public License v3.0](LICENSE).
