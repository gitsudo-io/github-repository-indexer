# GitHub repository indexer

A prototype service that indexes the issues and pull requests of GitHub repositories, and finds them again by words or by meaning. It receives GitHub webhooks and keeps its own copy of the data, behind its own API.

## What it can do

- **Receive and keep GitHub webhooks.** It checks the signature and saves each delivery. The saved events are the source of truth: the tables can be built again from them.
- **Index issues and pull requests.** A background job projects each event into tables, and embeds the title and the body (Qwen3-Embedding-0.6B) for search by meaning.
- **Backfill a repository.** `scripts/backfill.py` reads the old issues, pull requests and links of a repository from GitHub, and queues them for indexing. With `--queue`, `scripts/backfiller.py` does it in the background and continues after a failure.
- **Search.** `GET` and `POST /search` give lexical, dense (meaning) or hybrid search over issues and pull requests, with filters for the repository, the kind, the state and the labels. A reranker can improve the order.
- **Find related items.** `GET /find-related/{owner}/{repository}/{number}` gives the issues and pull requests that are like one item. Links that GitHub records, such as "closes #12", come first.
- **Measure itself.** Scripts measure the quality and the speed of the search against golden data: queries, links and duplicates (`eval/`).

It does not yet find possible duplicates. The golden data for this is in `eval/duplicates/`.

## Run it

You need [uv](https://docs.astral.sh/uv/), and Podman or Docker for Postgres.

```sh
uv sync --extra embedding        # the extra has the embedding model
podman compose up -d             # Postgres with pgvector
export INDEXER_DATABASE_URL=postgresql://indexer:indexer@127.0.0.1:5432/indexer
export INDEXER_GITHUB_WEBHOOK_SECRET=<a secret that you choose>
uv run scripts/migrate-db.py
uv run uvicorn indexer.app:app --reload --reload-dir src --port 8080 --log-config scripts/uvicorn-log.json
curl http://127.0.0.1:8080/readyz
```

The interactive API documentation is at <http://127.0.0.1:8080/docs>.

With [`just`](https://just.systems/), `just dev` starts the service on port 8081 with the same options and adds the log to `tmp/uvicorn.log`. `just check` runs the lint, the format check, the type check and the tests. Run `just` to list all commands.

## Learn more

- [docs/development.md](docs/development.md): the tools, the settings, the webhook setup, the scripts and how to run the checks.
- [docs/architecture.md](docs/architecture.md): how the code is built.
- [docs/adrs/README.md](docs/adrs/README.md): why it is built this way.

## License

[GNU Affero General Public License v3.0](LICENSE).
