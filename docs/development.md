# Development

This document tells how to set up the tools that you need to work on the GitHub repository indexer. It assumes Linux or macOS and a standard shell (`bash` or `zsh`).

The project is at an early stage. Each pull request that adds or changes a tool, a command, a setting or a service also updates this document. Later sections (the service dependencies) come with the pull requests that add them. See the build plan for the order.

## 1. Tools

| Tool | Version | Used for | Installed by |
| :-- | :-- | :-- | :-- |
| [`uv`](https://docs.astral.sh/uv/) | Latest | Python versions, virtual environment, dependencies | You (see 1.1) |
| Python | 3.14 or later | Application | `uv` (see 1.2) |
| [`ruff`](https://docs.astral.sh/ruff/) | Latest | Python lint and format | `uv sync` (development dependency, see 1.3) |
| [`pyright`](https://microsoft.github.io/pyright/) | Latest | Python type check | `uv sync` (development dependency, see 1.3) |
| [Podman](https://podman.io/) and a compose provider | Latest | Runs the service dependencies (Postgres, Qdrant) from `docker-compose.yml` | You (see 1.4) |
| [`just`](https://just.systems/) | Latest | Short commands for the service and the checks (optional, see `justfile`). Install it with `brew install just` | You |
| [`direnv`](https://direnv.net/) | Latest | Activates the virtual environment and sets the `INDEXER_` settings when you enter the project folder | You (see 1.3) |
| A tunnel tool: [`ngrok`](https://ngrok.com/), [`cloudflared`](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/), or [VS Code port forwarding](https://code.visualstudio.com/docs/debugtest/port-forwarding) | Latest | Lets GitHub send webhooks to the application on your computer | You (see 1.5, and 6.2 to start the tunnel). You need only one. `ngrok` is the default |

The examples use Homebrew on macOS. On Linux, use the installer script or your package manager.

### 1.1 Install `uv`

macOS:

```sh
brew install uv
```

Linux or macOS, without Homebrew:

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Make sure that it works:

```sh
uv --version
```

### 1.2 Install Python

The project requires Python 3.14 or later. The file `.python-version` sets the version. `uv` reads this file and downloads Python if it is not installed. You do not have to install Python yourself.

To install Python 3.14 before you need it:

```sh
uv python install 3.14
```

Make sure that it works:

```sh
uv run python --version   # Python 3.14.x
```

### 1.3 Install the Python dependencies, `ruff` and `pyright`

Run this command in the root folder of the project:

```sh
uv sync
```

This command:

- Makes the virtual environment in `.venv/` (if it does not exist).
- Installs the application dependencies from `uv.lock`.
- Installs the development dependencies (`ruff`, `pyright`, `pytest`, `httpx2`).

`ruff` and `pyright` are project development dependencies. Thus all developers use the same versions. To add a new development dependency, use `uv add --dev <package>`.

Make sure that they work:

```sh
uv run ruff --version
uv run pyright --version
```

If you also want `ruff` or `pyright` outside this project (for example, for your editor), install them as global tools:

```sh
uv tool install ruff
uv tool install pyright
```

#### Set up `direnv`

`direnv` loads the file `.envrc` when you enter the project folder. Our `.envrc` activates the virtual environment (`.venv/`) and sets the `INDEXER_` settings (see section 3). With `direnv`, you can leave out `uv run` in the commands below. The commands show `uv run`, which also works without `direnv`.

macOS:

```sh
brew install direnv
```

Linux: install `direnv` with your package manager (for example `sudo apt install direnv`).

Add the shell hook to `~/.zshrc` (or `~/.bashrc` for `bash`), then start a new shell:

```sh
eval "$(direnv hook zsh)"    # for bash: eval "$(direnv hook bash)"
```

In the project folder, make your own `.envrc` from the example, and allow it:

```sh
cp .envrc.example .envrc
direnv allow
```

`direnv` stores its cache in `.direnv/`. Both `.envrc` and `.direnv/` are git-ignored. Run `direnv allow` again after you change `.envrc`.

### 1.4 Install Podman

The service dependencies (Postgres and Qdrant) run in containers. `docker-compose.yml` describes them. We use Podman locally. The file also works with Docker.

macOS:

```sh
brew install podman podman-compose
podman machine init     # one time only
podman machine start    # after each restart of your computer
```

Linux: install `podman` and `podman-compose` with your package manager (for example `sudo apt install podman podman-compose`). Linux does not need `podman machine`.

`podman compose` runs an external compose provider (`podman-compose` or `docker-compose`), so you need one of them.

Make sure that it works:

```sh
podman --version
podman compose version
podman run --rm docker.io/library/hello-world
```

### 1.5 Install a tunnel tool

GitHub sends webhooks to a public HTTPS URL. A tunnel gives the application on your computer such a URL. Install one of these tools. The project uses `ngrok` by default, and the commands that come later use it. The other tools also work, but you start them yourself.

Some tunnels get a new URL each time that they start. Then you must update the URL of the GitHub webhook. A script for this comes with the webhook setup.

#### `ngrok`

macOS:

```sh
brew install ngrok
```

Linux: see the [ngrok download page](https://ngrok.com/download/linux).

Sign up at <https://ngrok.com>, then add your auth token one time:

```sh
ngrok config add-authtoken <token>
```

A free ngrok account has one static domain. With it, the URL stays the same after a restart, so you do not have to update the webhook.

Make sure that it works:

```sh
ngrok version
```

#### `cloudflared`

macOS:

```sh
brew install cloudflared
```

Linux: see the [`cloudflared` downloads](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/).

A quick tunnel (`cloudflared tunnel --url http://localhost:8080`) needs no account, but it gets a new URL each time. A named tunnel keeps its URL, but it needs a domain in your Cloudflare account.

Make sure that it works:

```sh
cloudflared --version
```

#### VS Code port forwarding

VS Code can forward a port through a Microsoft dev tunnel. You need to sign in to VS Code with a GitHub or Microsoft account. There is nothing to install.

1. Open the **Ports** view (in the panel next to **Terminal**).
2. Click **Forward a Port**, and enter the port of the application (8080).
3. Right-click the port, then **Port Visibility** > **Public**. GitHub cannot reach a private port.

The forwarded address (it ends in `devtunnels.ms`) is the URL for the webhook. The URL usually stays the same after a restart, but this is not guaranteed.

## 2. Project layout

| Path | Contents |
| :-- | :-- |
| `justfile` | Short commands for development: `just dev`, `just check`, and others. Run `just` to list them |
| `pyproject.toml` | Project metadata, dependencies, and the `ruff`, `pyright` and `pytest` settings |
| `uv.lock` | Exact versions of all dependencies. Commit it with each dependency change |
| `.python-version` | The Python version that `uv` uses (3.14) |
| `src/indexer/` | The application package (`indexer`) |
| `src/indexer/app.py` | The FastAPI application (`create_app()` and `app`) |
| `docs/architecture.md` | How the code is built: the webhook listener, the domain model and the store |
| `docs/adrs/` | The architecture decision records: why the design is as it is. See `docs/adrs/README.md` |
| `src/indexer/config.py` | Settings (`pydantic-settings`) |
| `src/indexer/health.py` | `/healthz` and `/readyz` |
| `scripts/migrate-db.py` | Applies the SQL files of `db/migrations/`. See section 9 |
| `src/indexer/services/` | The use cases: `ProcessPullRequestEvents` and `ProcessIssueEvents` (the jobs: project the events and embed the pull requests or the issues), `BackfillPullRequests`, `SearchItems` and others |
| `scripts/local-redelivery.py` | Loads the delivery files of `tmp/` into `webhook_events`. See section 10.2 |
| `scripts/rebuild-tables.py` | Empties a table that is a projection of the events and fills it again from them. See section 10.1 |
| `scripts/index-pull-requests.py` | Embeds the pull requests and fills `pull_request_search`. See section 10.3 |
| `scripts/index-issues.py` | Embeds the issues and fills `issue_search`. See section 10.3 |
| `scripts/compute-related.py` | Computes the related lists that are missing or old, for all the items or for some of them (`--repository`, `--item`, `--after`, `--before`, `--first`, `--last`, `--direction`, `--force`). See section 10.10 |
| `scripts/refresh-word-stats.py` | Counts how common each word is in each repository, into `word_stats` (`ndoc`, `nentry`) and `word_stats_repositories` (the number of items). Run it by hand: `uv run scripts/refresh-word-stats.py [OWNER/REPO]` |
| `src/indexer/search.py` | `GET` and `POST /search`. See section 10.6 |
| `src/indexer/ports/reranker.py` | The `Reranker` port. The adapter is `RerankerQwen3Adapter`. See section 10.9 |
| `scripts/search-pull-requests.py` | Calls `/search` of a running service and prints the results. See section 10.6 |
| `scripts/export-links.py`, `eval/links/` | Writes the golden dataset of the links that GitHub records for a public repository. See section 10.10 |
| `scripts/export-duplicates.py`, `eval/duplicates/` | Writes the golden dataset of the duplicates of a public repository: the items that GitHub or the text marks as a duplicate of another one. It is for the evaluation of a later "find possible duplicates" feature. See section 10.11 |
| `scripts/export-labels.py`, `scripts/sample-labels.py`, `eval/labels/` | Write the labelled items as a train set and an eval set, and draw a small sample of the eval set. They are for a later label classifier. See section 10.12 |
| `scripts/evaluate-search.py`, `eval/queries/` | Measures the ways of searching with labelled queries. See section 10.7 |
| `scripts/benchmark.py`, `scripts/make-benchmark-queries.py` | Measures requests per second and latency of `/search`, and makes its queries. See section 10.8 |
| `scripts/backfill.py` | Reads the old pull requests and issues of a repository from GitHub and queues them. See section 10.5 |
| `scripts/backfiller.py` | Does the backfill jobs that `scripts/backfill.py --queue` added. See section 10.5 |
| `db/migrations/` | The migrations: `NNNN-description.sql` |
| `docker-compose.yml` | The services for local development (Postgres). See section 8 |
| `src/indexer/webhooks.py` | `POST /webhooks/github` |
| `src/indexer/domain/` | Types of the core with no framework: `Delivery` (the headers and the body; a later change adds a subclass for each event type), `Organization`, `Repository`, `PullRequestSnapshot` (what a `pull_request` event says about a pull request) |
| `src/indexer/ports/` | The ports, as `typing.Protocol`: `DeliveryStore`, `PullRequestProjection` |
| `src/indexer/adapters/outbound/` | The adapters of the ports: `DeliveryStorePostgresAdapter` (rows in `webhook_events`), `DeliveryStoreFileSystemAdapter` (files in `tmp/`, optional), `DeliveryStoreWithCopiesAdapter` (saves to one store and then to copies), `PostgresReadinessCheck` |
| `tests/fakes.py` | Fakes of the ports, for tests: `InMemoryDeliveryStore` |
| `tests/` | Tests (`pytest`) |
| `.envrc.example` | Example `direnv` file. Copy it to `.envrc` |
| `.github/workflows/ci.yml` | CI: lint, format check, type check, tests |

To add an application dependency, use `uv add <package>`. To add a development dependency, use `uv add --dev <package>`. Both commands update `pyproject.toml` and `uv.lock`.

## 3. Settings

The application reads its settings from environment variables with the `INDEXER_` prefix. In development, `direnv` sets them from `.envrc` (see 1.3). Edit `.envrc`, then run `direnv allow`. If you do not use `direnv`, export the variables yourself.

| Variable | Default | Meaning |
| :-- | :-- | :-- |
| `INDEXER_HOST` | `127.0.0.1` | Address that `uv run indexer` listens on |
| `INDEXER_PORT` | `8080` | Port that `uv run indexer` listens on |
| `INDEXER_GITHUB_WEBHOOK_SECRET` | None | The secret of the GitHub webhook. Required: the service does not start if it is not set or is empty. In `.envrc` it comes from `GITHUB_WEBHOOK_SECRET` in your environment (see 6.1) |
| `INDEXER_SAVE_DELIVERY_FILES` | `false` | When `true`, the application also saves each delivery as files in `INDEXER_TMP_DIR` (section 7), next to the row in Postgres (see 7.2). Postgres is always the main store |
| `INDEXER_TMP_DIR` | `tmp` | Folder for the delivery files, when `INDEXER_SAVE_DELIVERY_FILES` is `true` (see 7.2), and for `errors.jsonl`. The service adds each error, for example of a failed job, to `errors.jsonl` as one line of JSON. `index-pull-requests.py`, `index-issues.py` and `compute-related.py` do the same |
| `INDEXER_MODEL_BACKEND` | `auto` | The library that runs the models: `mlx`, `torch` or `auto` (MLX when it is installed, see section 10.9) |
| `INDEXER_JOB_WORKERS` | `2` | The number of worker threads. Each takes one batch at a time |
| `INDEXER_JOB_MAX_KEYS` | `16` | The most pull requests that one claim takes, and so the most texts in one embedding call |
| `INDEXER_JOB_DEBOUNCE_MS` | `100` | The time that the dispatcher waits after a webhook before it claims, so that events that arrive together become one batch |
| `INDEXER_JOB_RELATED` | `true` | With `false`, no job computes or refreshes the related lists. Use it for a large backfill. `/find-related` computes a missing list when you ask, and `scripts/compute-related.py` fills the lists later |
| `INDEXER_DATABASE_URL` | None | The URL of Postgres, for example `postgresql://indexer:indexer@127.0.0.1:5432/indexer`. Required: the service does not start without it (section 8) |
| `INDEXER_LOG_LEVEL` | `info` | `critical`, `error`, `warning`, `info`, `debug` or `trace` |

## 4. Run the application

For development, with automatic reload when a file changes:

```sh
uv run uvicorn indexer.app:app --reload --reload-dir src --port 8080 --log-config scripts/uvicorn-log.json
```

The `--log-config` option puts the local time at the start of each line of uvicorn, for example `2026-12-22 08:14:19,190 INFO ...`. The application and the libraries that use `logging`, for example `psycopg_pool`, also show the time. `uv run indexer` does the same without the option. `scripts/uvicorn-log.json` is a copy of `uvicorn_log_config()` in `src/indexer/logs.py`, and a test checks that the two are the same. To write the log to a file and to the terminal, add `2>&1 | tee -a tmp/uvicorn.log` to the command.

The option `--reload` does not reload the file `--log-config`. After a change to the file, stop the service and start it again. A program that writes to stderr with `print`, for example a progress bar, shows no time.

The `--reload-dir src` option limits the watch to `src/`. Changes in `.github`, `docs`, `eval`, `scripts` and `tests` do not restart the service.

With [`just`](https://just.systems/), `just dev` does the same. It loads `.envrc`, uses the absolute path of `scripts/uvicorn-log.json`, and adds the log to `tmp/uvicorn.log`. Its default port is 8081, the port to which the `repobud` forwarder sends the deliveries. Use `just dev 8080` for another port. Stop the service before you switch to a branch that does not have `scripts/uvicorn-log.json`: the reload then fails with `FileNotFoundError`.

This command does not read `INDEXER_HOST` or `INDEXER_PORT`, so give the port on the command line. The default port is 8080. The tunnel forwards to this port.

Without reload, with the host, port and log level from the settings:

```sh
uv run indexer
```

Make sure that it works:

```sh
curl http://127.0.0.1:8080/healthz   # {"status":"ok"}
curl http://127.0.0.1:8080/readyz    # {"status":"ready","checks":{"postgres":true}}
```

- `/healthz` (liveness) returns 200 while the process serves requests.
- `/readyz` (readiness) runs a check for each service dependency, and returns 503 if one fails. There is one check today: `postgres`.

The interactive API documentation is at <http://127.0.0.1:8080/docs>.

## 5. Lint, format, type check and test

CI runs these four commands on each pull request and on each push to `main`. Run them before you push:

```sh
uv run ruff check           # lint
uv run ruff format --check  # format check
uv run pyright              # type check
uv run pytest               # tests
```

`just check` runs the four commands in this order, and `just lint`, `just format-check`, `just typecheck` and `just test` run one each. `just test -m slow` passes the arguments to `pytest`.

To fix lint findings and format the code:

```sh
uv run ruff check --fix
uv run ruff format
```

## 6. Setting up the GitHub webhook

GitHub sends an event (for example a new issue) to the application as a webhook. Each delivery is signed with a secret that only GitHub and you know. The application accepts a delivery only if the signature is valid. To set this up, you need a secret, a tunnel, and the webhook on GitHub.

### 6.1 Choose the secret

The secret is the setting `INDEXER_GITHUB_WEBHOOK_SECRET` (see section 3). The service does not start without it, and it does not start if the secret is empty. This stops anyone from signing a delivery with an empty key.

1. Make a long random secret:

   ```sh
   openssl rand -hex 32
   ```

2. Put the secret in the environment variable `GITHUB_WEBHOOK_SECRET`, for example in `~/.zshenv` or in your password manager's shell integration. Do not put it in a file of the project. `.envrc.example` already sets `INDEXER_GITHUB_WEBHOOK_SECRET` from `GITHUB_WEBHOOK_SECRET`.

3. In the project folder, run `direnv allow` again (see 1.3), and start the application in the same shell (see section 4). If the application was already running, restart it. The application reads the secret one time, when it starts.

Use the same value in the **Secret** field of the webhook on GitHub (see 6.3).

### 6.2 Start the tunnel

GitHub must reach the application through a public HTTPS URL (see 1.5). Start the application on port 8080 (see section 4). Then start the tunnel.

Add your ngrok auth token one time. Get it from <https://dashboard.ngrok.com/get-started/your-authtoken>:

```sh
ngrok config add-authtoken <token>
```

Start the tunnel to the application on port 8080. Use your free static domain from <https://dashboard.ngrok.com/domains>. A free account cannot choose a custom name:

```sh
ngrok http 8080 --url https://<static-domain>.ngrok-free.app
```

The payload URL of the webhook is then `https://<static-domain>.ngrok-free.app/webhooks/github`.

To see the requests that reach the tunnel, use the ngrok web interface at <http://localhost:4040>, or:

```sh
curl -s localhost:4040/api/requests/http
```

| ngrok error | Meaning |
| :-- | :-- |
| `ERR_NGROK_4018` | No auth token. Run `ngrok config add-authtoken` |
| `ERR_NGROK_105` | The auth token is not valid. Copy it again from the dashboard |
| `ERR_NGROK_313` | A custom domain needs a paid plan. Use your static `ngrok-free.app` domain |

### 6.3 Create the webhook

In the GitHub repository, go to **Settings** > **Webhooks** > **Add webhook**, and set:

| Field | Value |
| :-- | :-- |
| **Payload URL** | `https://<static-domain>.ngrok-free.app/webhooks/github` |
| **Content type** | `application/json` |
| **Secret** | The value of `GITHUB_WEBHOOK_SECRET` (see 6.1) |
| **SSL verification** | Enable SSL verification |
| **Which events** | **Let me select individual events**. Select **Issues**, **Issue comments**, **Pull requests**, **Pull request review comments** and **Repositories** |
| **Active** | On |

Click **Add webhook**. GitHub sends a `ping` event at once. Make sure that the delivery has a 202 response: open the webhook, then **Recent Deliveries**. The application stores the delivery in Postgres (see section 7). If the response is 401, the secret on GitHub is not the same as `GITHUB_WEBHOOK_SECRET`. If the application does not start, it has no secret (see 6.1). If GitHub cannot connect, check the tunnel (see 6.2).

You can also create the webhook with the [GitHub CLI](https://cli.github.com/). The command reads the secret from `GITHUB_WEBHOOK_SECRET`, so the secret does not show in your shell history:

```sh
REPO=gitsudo-io/github-repository-indexer

gh api "repos/$REPO/hooks" \
  -f name=web -F active=true \
  -f 'config[url]=https://<static-domain>.ngrok-free.app/webhooks/github' \
  -f 'config[content_type]=json' \
  -f "config[secret]=$GITHUB_WEBHOOK_SECRET" \
  -f 'events[]=issues' -f 'events[]=issue_comment' -f 'events[]=pull_request' \
  -f 'events[]=pull_request_review_comment' -f 'events[]=repository'
```

To change the secret later, change it in the webhook on GitHub and in `GITHUB_WEBHOOK_SECRET`, run `direnv allow`, and restart the application.

## 7. Test the webhook

`POST /webhooks/github` receives GitHub webhooks. It checks the `X-Hub-Signature-256` header: the HMAC-SHA256 of the raw body, with the webhook secret as key. It compares the two values in constant time. After a valid signature, it stores the delivery in Postgres (the table `webhook_events`, see 7.1), logs one line (the event type, the action, the delivery ID, the repository and where the delivery is), and returns 202. The application does not log the payload, and it does not store a delivery with a wrong signature. The service does not start without `INDEXER_DATABASE_URL` (see section 8).

To keep a copy of each delivery as files, set `INDEXER_SAVE_DELIVERY_FILES=true` (see 7.2). Postgres stays the main store.

| Response | Meaning |
| :-- | :-- |
| 202 | The signature is valid. A `ping` event gets `{"status":"pong"}` |
| 401 | The signature is missing or wrong |
| 400 | The signature is valid, but the body is not a JSON object (a body that is not JSON is still saved, see above), or a header (`X-GitHub-Delivery` or `X-GitHub-Hook-Installation-Target-ID`) is missing or has characters other than letters, digits, `_` and `-` |
| 503 | `INDEXER_GITHUB_WEBHOOK_SECRET` is not set (the service does not start in this case, so this is a second safety check) |

To send a delivery again, use **Recent Deliveries** > **Redeliver** on the webhook's page on GitHub.

To test without GitHub, sign the body with your secret:

```sh
BODY='{"zen": "hello"}'
SIG="sha256=$(printf '%s' "$BODY" | openssl dgst -sha256 -hmac "$GITHUB_WEBHOOK_SECRET" | awk '{print $NF}')"
curl -X POST http://127.0.0.1:8080/webhooks/github \
  -H 'Content-Type: application/json' -H 'X-GitHub-Event: ping' \
  -H 'X-GitHub-Delivery: test-1' -H 'X-GitHub-Hook-Installation-Target-ID: 0' \
  -H "X-Hub-Signature-256: $SIG" -d "$BODY"
```

The application then stores the delivery (look at the row, see 7.1). Without the `X-Hub-Signature-256` header, the application answers 401.

### 7.1 Deliveries in Postgres

Each delivery is one row of `webhook_events`. Start Postgres (section 8), apply the migrations (section 9), and set `INDEXER_DATABASE_URL` in `.envrc`. The key of the table is the delivery ID (`X-GitHub-Delivery`), so a redelivery does not add a row, and the first one stays. Look at the rows with `psql` (section 8):

```sql
SELECT delivery_id, target_id, event, action, status, received_at FROM webhook_events ORDER BY received_at DESC LIMIT 10;
```

If `INDEXER_DATABASE_URL` is not set, the application does not start.

### 7.2 Keep a copy as files

For debugging, you can also save each delivery as files. Set this in `.envrc`:

```sh
export INDEXER_SAVE_DELIVERY_FILES=true
```

The application then saves the delivery in the folder `tmp/<target id>/deliveries/`, in the folder where it runs, in addition to the row. `<target id>` is the `X-GitHub-Hook-Installation-Target-ID` header (the ID of the repository). The folder depends on the kind of the delivery:

| Event (`X-GitHub-Event`) | Folder |
| :-- | :-- |
| `pull_request` | `deliveries/pull_requests/<action>/`, where `<action>` is the `"action"` of the payload: `opened`, `synchronize`, `closed`, ... Without a usable action (it is missing, or not a safe name), `deliveries/pull_requests/` |
| `issues` | `deliveries/issues/<action>/`, in the same way (`opened`, `edited`, `closed`, ...). Without a usable action, `deliveries/issues/` |
| `push` | `deliveries/push/` |
| `label` | `deliveries/labels/` (no action folder) |
| any other (`ping`, `create`, `star`, ...) | `deliveries/other/` |

`<ms>` is the time of the save, in milliseconds since the Unix epoch. The delivery ID is in the headers file. It saves two files in that folder:

- `<ms>` has the HTTP headers, one `name: value` line each. The names are in lower case.
- `<ms>.json` has the body, pretty printed.

If the body is not JSON, it saves one file only. `<ms>` then has everything: the headers, a blank line, and the body as received. The application then answers 400. A redelivery is saved as a new entry, with a new `<ms>`, and it does not replace the first one. If a file with that millisecond exists, the application uses the next millisecond. The `tmp/` folder is git-ignored. The setting `INDEXER_TMP_DIR` changes its place.

The files are a copy. If saving them fails (for example the disk is full), the application logs the error and goes on, and the delivery is still in Postgres. If Postgres fails, the application answers with an error, and GitHub can send the delivery again.

### 7.3 Check the webhook with `gh api`

These commands use the [GitHub CLI](https://cli.github.com/) (`brew install gh`, then `gh auth login`). Set the repository and the webhook ID first:

```sh
REPO=gitsudo-io/github-repository-indexer

# List the repository's webhooks (ID, URL, events, active)
gh api "repos/$REPO/hooks" --jq '.[] | {id, url: .config.url, events, active}'

HOOK_ID=<id from the list>

# Show one webhook, with its last response from the application
gh api "repos/$REPO/hooks/$HOOK_ID" --jq '{url: .config.url, events, active, last_response}'

# Send a new ping event
gh api -X POST "repos/$REPO/hooks/$HOOK_ID/pings"

# List recent deliveries (ID, event, status code)
gh api "repos/$REPO/hooks/$HOOK_ID/deliveries" --jq '.[] | {id, event, action, status_code, delivered_at}'

# Show one delivery, with its request and the application's response
gh api "repos/$REPO/hooks/$HOOK_ID/deliveries/<delivery id>"

# Send a delivery again
gh api -X POST "repos/$REPO/hooks/$HOOK_ID/deliveries/<delivery id>/attempts"
```

## 8. Services: Postgres

`docker-compose.yml` starts the services that the application needs. Today it has one: Postgres 19, from the image `pgvector/pgvector:1.0.0-pg19` (it has the `vector` extension). After you change the image, run `podman compose up -d` again. The data stays only if the major version of Postgres is the same (see 8.1). The settings are for local development only (user, password and database are all `indexer`). The port is bound to `127.0.0.1`.

Make sure that Podman runs (`podman machine start` on macOS, see 1.4). Then:

```sh
podman compose up -d        # start Postgres; the data stays in the volume `postgres19-data`
podman compose ps           # the status must be "healthy"
podman compose logs postgres
podman compose stop         # stop; the data stays
podman compose down         # remove the container; the data stays
podman compose down -v      # remove the container and the data (reset the database)
```

Connect with `psql`:

```sh
podman compose exec postgres psql -U indexer -d indexer
```

Tell the application where Postgres is. The application needs it and does not start without it. In `.envrc` (see `.envrc.example`):

```sh
export INDEXER_DATABASE_URL=postgresql://indexer:indexer@127.0.0.1:5432/indexer
```

Run `direnv allow`, then start the application. `GET /readyz` has a `postgres` check:

```sh
curl -i localhost:8080/readyz   # 200 {"status":"ready","checks":{"postgres":true}}
```

When Postgres is stopped, `/readyz` returns 503 and `"postgres": false`. The application still starts and `/healthz` stays green. After Postgres comes back, the pool reconnects with a back-off, so `/readyz` can stay red for up to about 15 seconds.

If you do not use `docker-compose.yml`, your Postgres needs the `vector` extension (pgvector). At start-up, the application checks three things, and it stops with an error that says which one failed: the extension is **available** (Postgres has its files; stock Postgres does not), it is **installed** in the database (migration `0005` creates it, so run `uv run scripts/migrate-db.py` first), and it is **usable** (a query with the `vector` type and the cosine operator works). If Postgres is not reachable at start-up, the application only logs a warning and starts. The check is `require_vector_extension` in `src/indexer/app.py`, and its tests are in `tests/test_vector_extension.py`.

The tests with the `postgres` marker in `tests/test_postgres.py` use this Postgres. They are skipped when it is not running. To use another database, set `INDEXER_TEST_DATABASE_URL`.

### 8.1 Move the data to a new major version of Postgres

A new major version cannot start on the files of an old one. Move the data with a dump and a restore. These steps move a database from Postgres 17 (volume `postgres-data`) to Postgres 19 (volume `postgres19-data`).

1. Stop the application. Make sure that no script writes to the database.
2. With the old `docker-compose.yml` still running, make a dump outside the repository:

   ```sh
   podman compose exec -T postgres pg_dump -U indexer -Fc indexer > ../indexer.dump
   ```

3. Run `podman compose down` (the old volume stays). Get the new `docker-compose.yml`, and run `podman compose up -d`. It makes an empty database in the new volume. The old volume does not change.
4. Restore the dump before you run a migration or start the application:

   ```sh
   podman compose exec -T -e PGOPTIONS="-c maintenance_work_mem=1GB" postgres pg_restore -U indexer -d indexer --exit-on-error < ../indexer.dump
   podman compose exec -T postgres psql -U indexer -d indexer -c ANALYZE
   ```

To go back, use the old `docker-compose.yml` and run `podman compose up -d`. The old volume does not have the data that was written after the dump. When you do not need it, remove it with `podman volume rm github-repository-indexer_postgres-data`. `podman compose down -v` does not remove it, because the compose file does not name it.

GitHub does not send a failed delivery again by itself. After the application starts, send the deliveries of the down time again (section 7.3).

## 9. Database migrations

The schema of the database is made of plain SQL files in `db/migrations/`. The script `scripts/migrate-db.py` applies them. We do not use Alembic.

### 9.1 Add a migration

1. Make a file `db/migrations/NNNN-description.sql`. `NNNN` is the next four-digit number (`0001`, `0002`, ...). The description is lowercase words joined with hyphens, for example `0003-add-repositories-table.sql`.
2. Write the SQL in the file. The script runs each file in one transaction: if one statement fails, nothing of that file stays.
3. Run the script (section 9.2).

Migrations are append-only. Never edit a migration that is applied: every schema change is a new numbered file (see ADR 0005). To undo a change, add a new migration. The script warns about a changed file and does not apply it again.

### 9.2 Run the script

Start Postgres (section 8) and set `INDEXER_DATABASE_URL`. Then:

```sh
uv run scripts/migrate-db.py            # apply the new files
uv run scripts/migrate-db.py --strict   # also exit with 1 on a warning (CI uses this)
uv run scripts/migrate-db.py --reset    # drop the database, create it again, then migrate
```

The script makes the table `migrations` on the first run. It has one row for each applied file: `filename`, `file_mtime`, `file_size`, `sha256` and `applied_at`. Then, in order of file name, it prints `unchanged <file>` or `applied <file>`, and at the end `applied N, unchanged N, warnings N`. If the table `migrations` exists but its columns are not the expected ones, the script prints the difference and stops.

With `--reset`, the script drops the database in `INDEXER_DATABASE_URL` and creates it again. Then it applies all the files to the empty database. Use it only to start again from nothing, not to apply an edit of a migration that is applied (see ADR 0005). It also deletes `webhook_events`, the source of truth for the other tables (see section 10). It works together with `--strict` and `--dir`. It is destructive, so the script prints a warning before it changes anything:

```text
WARNING: --reset will DROP the database 'indexer' on host 127.0.0.1, port 5432.
ALL data in this database will be lost.
Type 'yes' to continue:
```

Type exactly `yes`. Any other answer, or no input, prints `aborted` and exits with 1. The database stays as it was. There is no option to skip the question. The script connects to the database `postgres` of the same server to drop and create the database. It stops other connections to the database, and it also works when the database does not exist yet.

Exit codes: 0 for success, 1 for an error (a failing file, a wrong `migrations` table, no connection, a failed drop or create; also a warning with `--strict`, or an answer other than `yes` to the `--reset` question), 2 when `INDEXER_DATABASE_URL` is not set, has no database name with `--reset`, or the folder does not exist.

### 9.3 Warnings

| Warning | Meaning | What to do |
| :-- | :-- | :-- |
| `<file> was changed after it was applied: ...` | The SHA-256, size or mtime of an applied file is not the recorded one. The message shows both values. The script does not apply the file again | If the content changed, put it back and add a new migration. If only the mtime differs, see below |
| `<file> is new but sorts before the already applied <file>` | A new file has a name that sorts before the last applied file. The script still applies it | Check that the order does not matter. Use the next number for new files |
| `<file> was applied, but the file is no longer in <folder>` | The database has a row for a file that is not there | Put the file back. Do not delete migrations |
| `<file> does not match NNNN-description.sql` | The file name is not in the expected form | Rename the file |

Git does not keep the modification time of a file. After a fresh clone, or in CI with a database that was migrated on another computer, every applied file shows an `mtime` warning, although the content is the same. The SHA-256 and the size show a real change.

An error in a file prints the file name and the Postgres message, detail and position. The file is not recorded, and the later files do not run. Fix the file and run the script again.

### 9.4 Tests

`tests/test_migrate_db.py` runs the script against the compose Postgres. Each test makes a new database and drops it at the end. The tests are skipped when Postgres is not running.

## 10. Tables from the events

The tables `pull_requests`, `pull_request_labels`, `issues`, `issue_labels`, `labels`, `repositories` and `repository_owners` are projections of `webhook_events`. Two things write them with the same rules:

- **The live projector.** When a `pull_request` delivery arrives, the service saves it and then updates the tables in one transaction. The log has one line for the result, for example `Delivery <id>: projection applied`. The result is `applied`, `stale` (the table has a newer version of the pull request, so nothing changed), `ignored` (not a `pull_request` event) or `invalid` (a payload that the projector cannot read). A projection that fails with an error never fails the webhook: GitHub still gets 202, and the log has the error and the advice to run the rebuild. Events can arrive in any order: each row changes only if the event is not older than the row (`updated_at`).
- **The rebuild script** (section 10.1), which empties a table and replays all the events.

### 10.1 Rebuild a table from the events

`webhook_events` is the source of truth. A table such as `pull_requests` is a projection of it: the script `scripts/rebuild-tables.py` can empty it and fill it again from the events at any time.

```sh
uv run scripts/rebuild-tables.py --table owners
uv run scripts/rebuild-tables.py --table repositories
uv run scripts/rebuild-tables.py --table labels
uv run scripts/rebuild-tables.py --table pull_requests
uv run scripts/rebuild-tables.py --table issues
```

Give `--table` more than once, or a list with commas, to rebuild several tables in one run. `--all` rebuilds all five. One of `--table` and `--all` is required.

```sh
uv run scripts/rebuild-tables.py --table labels,pull_requests
uv run scripts/rebuild-tables.py --table pull_requests --table labels   # the same
uv run scripts/rebuild-tables.py --all
```

The script puts the tables in the order of the dependency graph (`DEPENDS_ON` in the script), whatever the order of the arguments, and does one pass over the events. For each event it writes the tables that the event needs first, and then the tables that need them. So for an event, the labels go in before the pull request.

```mermaid
flowchart LR
    owners --> repositories
    repositories --> labels
    owners --> pull_requests
    repositories --> pull_requests
    labels --> pull_requests
    owners --> issues
    repositories --> issues
    labels --> issues
```

An arrow means "is needed by". `--table` is one of `owners`, `repositories`, `labels`, `pull_requests` and `issues`. The script reads `INDEXER_DATABASE_URL`, deletes all the rows of that table, and replays the events that the table is made from: the `pull_request` events for `pull_requests`, the `issues` events for `issues`, and both kinds for `owners`, `repositories` and `labels`. It does this in one transaction. If anything fails, the transaction rolls back and the tables keep their rows (all of them, if you gave more than one).

Each table is rebuilt alone: the script writes only that table. The only exceptions are `pull_requests`, which also deletes and makes again its rows in `pull_request_labels`, and `issues`, which does the same for `issue_labels` (the `labels` list of each event gives them). The tables point to each other with foreign keys (see the graph). To rebuild everything, use `--all`, or rebuild them in the order of the graph. If a table needs a table that has old or missing rows, a foreign key fails. This is an accepted risk for now. The script then prints the error and a hint with the table to rebuild first, for example `Rebuild repositories first: uv run scripts/rebuild-tables.py --table repositories (or both together: --table repositories,labels)`. The foreign keys are checked at the commit, so a table that other tables point to (for example `labels`) can be rebuilt while they have rows, if the events name all the rows that they use. If not, the script says which table to rebuild.

How the replay works:

- An event has the whole pull request, not only what changed. So one event is enough to make the row.
- The events are applied in the order of the `updated_at` of the pull request, and then in the order in which they arrived. An event that is older than the row changes nothing. So the order in which GitHub delivered the events does not matter.
- The script reads the JSON copy of an event (`payload`). That copy is empty when the body has `\u0000`, so for such an event the script reads the exact bytes (`body`).
- A label has no time of its own. It gets the `updated_at` of the pull request in the event, so the newest event gives the newest version of a label. The label events (`label`) are saved but not used yet.
- An event that does not have the fields that we need is skipped with a warning.

The script prints a summary, for example `rebuilt pull_requests: deleted 3, read 10 events, applied 10, older 0, invalid 0`. Here "older" is the number of events that were not applied because the row was newer. For `labels`, the numbers count labels, not events. Exit codes: 0 for success, 1 for an error, 2 when the arguments or `INDEXER_DATABASE_URL` are not valid.

**Keep the events.** If you recreate the database (for example with `--reset`, see 9.2), you lose `webhook_events`, and then nothing can rebuild the tables. GitHub keeps the deliveries of a webhook for only about three days. The files in `tmp/` are not a full copy. The service only misses an event if it is not running when GitHub sends it. A missed event leaves a table wrong, for example a pull request that stays `open` after it was merged. You can send a delivery again from GitHub (see 7.2), and then run the rebuild. If you have the files of the file store (see 7.2), you can load them into the table again (see 10.2).

The tests are in `tests/test_rebuild_tables.py`. They skip when Postgres is not running.

### 10.2 Load the delivery files into `webhook_events`

If `INDEXER_SAVE_DELIVERY_FILES=true` was on, the file store has a copy of each delivery in `tmp/<repository id>/deliveries/`. The script `scripts/local-redelivery.py` reads those files and inserts the deliveries directly into `webhook_events`. It sends nothing to the service and nothing to GitHub.

```sh
uv run scripts/local-redelivery.py --dry-run     # read the files, show the numbers, insert nothing
uv run scripts/local-redelivery.py               # insert
uv run scripts/local-redelivery.py --repo-id 1495490916   # only one repository
uv run scripts/local-redelivery.py --tmp-dir /path/to/tmp # another folder (default: INDEXER_TMP_DIR, or tmp)
```

How it works:

- It reads the files in all the folders of `deliveries/` (`pull_requests/<action>/`, `issues/<action>/`, `push/`, `labels/`, `other/`, and the files of older versions in `deliveries/` itself). It puts the deliveries in the order of the number in the file name, which is the time of the save in milliseconds. That time becomes `received_at`.
- The insert is idempotent, like the service. A delivery that is in the table already (same `X-GitHub-Delivery`) does not change, and the oldest file of a delivery wins. So you can run the script again, and a redelivery that was saved twice gives one row.
- All inserts happen in one transaction. A file that cannot be read (for example it has no delivery ID) is skipped with a warning, and the other files are loaded.
- It does not check the signature again. The service did that before it saved the files.

The files have only what the file store saved. The `body` column therefore has the JSON text as saved (pretty printed), not the exact bytes that GitHub sent. The column `payload` is the same JSON, so the rebuild of a table gives the same result.

It prints, for example, `read 15 files: inserted 15, already there 0, skipped 0`. Exit codes: 0 for success, 1 for a database error, 2 when `INDEXER_DATABASE_URL` is not set (a dry run does not need it) or the folder does not exist. A typical use is to recreate the database with `uv run scripts/migrate-db.py --reset`, load the files, and then run `uv run scripts/rebuild-tables.py --all`.

The tests are in `tests/test_local_redelivery.py`. They write the files with the real file store, so they also check that the script reads what the service saves.

### 10.3 Index the pull requests for search

`pull_requests` has a `tsvector` column that the database fills. `pull_request_search` is a projection of `pull_requests`: it has the hash of the text that was embedded. The embedding itself is in `item_embeddings`, one table for both kinds, with the HNSW index (ADR 0018). The script `scripts/index-pull-requests.py` fills both tables in one transaction. It needs the extra `embedding` (torch and sentence-transformers, and on a Mac with an Apple chip also `mlx-lm`, see section 10.9) and the model `Qwen/Qwen3-Embedding-0.6B` (the first run downloads it):

```sh
uv sync --extra embedding
uv run --extra embedding scripts/index-pull-requests.py                # new and changed pull requests
uv run --extra embedding scripts/index-pull-requests.py --rebuild      # delete all the rows (also in item_embeddings), then embed all
uv run --extra embedding scripts/index-pull-requests.py --item pull_request:5918758250   # only this pull request (GitHub ID)
```

With `--item pull_request:ID` (you can repeat it), the script indexes only that pull request. `ID` is the number that GitHub gives to the pull request, the same as the `key` of a job in the `jobs` table. The rule below still applies: a pull request that is current is left alone. You cannot use `--item` with `--rebuild`, and each script accepts only its own kind (it names the other script if you give it the other kind). To index the pull requests of a failed job again, use their IDs, then run `scripts/compute-related.py` for them.

The script embeds a pull request only when it has no row, or when the hash of its title and body is not the same as the saved hash. A change of state or labels needs no new embedding: the job copies the new state and labels to `item_embeddings` (and so does `scripts/rebuild-tables.py`). So you can run it after each rebuild of `pull_requests` (section 10.1), which keeps the search rows. Check the result with `psql`:

```sql
SELECT kind, id, vector_dims(embedding) FROM item_embeddings;
```

The issues have the same tables and the same script: `issues` has a `tsvector` column, `issue_search` has the hash, the embeddings are in `item_embeddings`, and `scripts/index-issues.py [--rebuild] [--item issue:ID ...]` fills them, with the same rule (the hash of the title and the body). It needs migration `0009`. The two kinds share the embedder, so they share the model.

### 10.4 The jobs inside the service

Run `uv run scripts/migrate-db.py` (it makes the `jobs` table). Use `uv sync --extra embedding` once, so that the model can load. Then start the service as usual (section 4). The job workers always run, in this one process; for local development you do not need a second one.

- The webhook saves each `pull_request` event and each `issues` event, with one job, in one transaction, and answers `202`. The request does not project: the job does.
- A dispatcher claims jobs after the debounce time, only when a worker is free, and gives the claim to that worker. The worker projects the newest event of the pull request, then embeds the new or changed texts in one call, and saves the vectors. The model loads when the first job runs.
- There are four kinds of job: `pull_request`, `issue`, `related` and `issue_related`. A `pull_request` or `issue` job projects the event, then embeds the item. If the title or the body is new or changed, it adds a related job for the item (section 10.10). A label, a state change or a second delivery of the same text embeds nothing and adds no job.
- If a job fails, it runs again after 1 minute, then after 2, 4 and so on, at most 1 hour. After 8 tries its status is `failed`, and `last_error` says why. A done job is deleted (ADR 0020).
- `scripts/index-pull-requests.py` and `scripts/index-issues.py` are not needed for new events. Use it to repair the index, or to rebuild it after a change of the model (`--rebuild`).
- To see the queue: `SELECT status, count(*) FROM jobs GROUP BY status;`, and for the errors: `SELECT kind, key, last_error FROM jobs WHERE status = 'failed';`

### 10.5 Backfill the old pull requests and issues of a repository

A webhook only tells us about pull requests and issues that change after the webhook exists. To index the older ones, read them from the GitHub REST API. One script does both:

```sh
uv run scripts/backfill.py gitsudo-io/github-repository-indexer
uv run scripts/backfill.py gitsudo-io/github-repository-indexer --since 2026-01-01
uv run scripts/backfill.py https://github.com/gitsudo-io/github-repository-indexer
uv run scripts/backfill.py gitsudo-io/github-repository-indexer --no-cache
uv run scripts/backfill.py gitsudo-io/github-repository-indexer --kind issues      # or pull-requests
uv run scripts/backfill.py gitsudo-io/github-repository-indexer --limit 1000       # one batch
```

`--kind` is `all` (the default), `pull-requests`, `issues` or `links` (the recorded links: see section 10.10). The script saves each pull request as a synthetic `pull_request` event (the action is `backfill`, and the delivery ID is `backfill-{repository ID}-{number}-{time of the last update}`) and each issue as a synthetic `issues` event (the delivery ID is `backfill-issue-{repository ID}-{number}-{time of the last update}`). Each has one job, in one transaction. GitHub also puts the pull requests in the list of issues: the script leaves them out. An item of that list has no `repository` object, so the script reads it once with `GET /repos/{owner}/{repo}`. It does not project or embed. The job workers of the service do that (section 10.4), the same way as for a real event. If the service is not running, the jobs wait in the `jobs` table. Because the events are in `webhook_events`, `scripts/rebuild-tables.py` keeps the backfilled pull requests.

- `INDEXER_DATABASE_URL` is required. `INDEXER_GITHUB_TOKEN` is optional: a public repository works without it, but GitHub then gives only 60 requests for each hour (a page has 100 pull requests). When GitHub says that the limit is reached, the script waits until the limit resets (for up to two minutes), and then stops with an error.
- You can run the script again. A pull request that did not change keeps its delivery ID, so its event is saved once. It gets one more job, and the job does not embed it again because the hash of its text is the same.
- The repository is `OWNER/REPO`, or the URL of its page on github.com, with or without the scheme (`https://github.com/OWNER/REPO` or `github.com/OWNER/REPO`). Other hosts are not supported.
- `--since` stops the reading at the first pull request that was updated before the date.
- ETags: the script remembers the ETag of each page that GitHub gave, in the file `tmp/github-etags.csv` (git ignores `tmp/`). On the next run it sends `If-None-Match`. For a page that did not change, GitHub answers `304 Not Modified` with no body, and this request does not count against the primary rate limit. The script skips that page and goes on to the next one (the file also keeps the `next` link). The script prints how many pages were not modified. It remembers a page only after it saved all the pull requests of the page, so a failure does not hide a page. One changed pull request moves up in the list (the order is by the last update), so the pages before its old place change too, and the script reads them again. The file is a cache: you can delete it. `--no-cache` reads every page again and does not use or change the file. Use it, or delete the file, if you deleted rows of `webhook_events` and want the pull requests back.
- Batches: with `--limit N`, each run queues at most N pull requests and at most N issues, the most recently created first, and the next run continues where this one stopped. The position of each list is in `tmp/backfill-{pulls,issues}-{owner}--{repo}.json`. `--no-cache` starts again from the newest item. A batch does not use the ETags, does not read the links, and does not go with `--since`. An item that is made after the first batch is not read by a later batch: use `--since` for it.
- Queued backfills (ADR 0020): `--queue` adds a job and reads nothing. Run the backfiller to do the jobs. It saves the progress after each page, so it continues there after Ctrl-C, a crash or a rate limit. `--queue` does not read the links and does not go with `--no-cache`.

  ```sh
  uv run scripts/backfill.py astral-sh/ruff --queue
  uv run scripts/backfiller.py            # waits for more jobs
  uv run scripts/backfiller.py --once     # stops when no job can run
  ```

  To see the jobs: `SELECT id, owner, name, status, progress_kind, progress_queued, failures, last_error FROM backfill_jobs;`

- The tests are in `tests/test_backfill_queue.py`, `tests/test_backfill.py`, `tests/test_backfill_issues.py` and `tests/test_backfill_batch.py`. They use `httpx2.MockTransport`, so they do not call GitHub.

### 10.6 Search the issues and pull requests

With `INDEXER_DATABASE_URL` set, the service has `/search`. It needs `uv sync --extra embedding` for the modes that use the model. The first search that needs the model loads it (about 5 seconds), and the next ones take about 100 ms.

```sh
curl -s 'http://127.0.0.1:8080/search?query=retry+logic+for+webhooks&limit=5'
curl -s 'http://127.0.0.1:8080/search?query=cache&mode=lexical&state=open&label=bug&label=docs'
curl -s 'http://127.0.0.1:8080/search?query=tuple+items&kind=issue'
curl -s -X POST http://127.0.0.1:8080/search -H 'content-type: application/json' \
  -d '{"query": "retry logic", "repository": "gitsudo-io/github-repository-indexer", "limit": 5}'
```

- `mode`: `hybrid` (the default), `lexical` (words only, no embedding model) or `dense` (meaning only). Hybrid takes the best 50 results of each part and fuses them with reciprocal rank fusion (RRF, constant 60). The scores of two modes are not comparable.
- `kind`: `all` (the default: issues and pull requests), `pull_request` or `issue` (ADR 0013).
- Filters: `repository` (`owner/name`), `state` (`open` or `closed`), and `label` (`labels` in the JSON body). A result must have all the labels. `limit` is 1 to 50 (the default is 10).
- Each result has `kind`, `id`, `number`, `title`, `url`, `state`, `repository`, `score`, `rerank_score` and `snippet`.
- `rerank` (`false` by default, see ADR 0010): with `rerank=true`, the search takes the best 10 results (or `limit`, if it is more), and a reranker (section 10.9) puts them in a better order. The results are then in the order of `rerank_score` (0 to 1). `score` stays the score of the search. Without `rerank`, `rerank_score` is `null`, and the search is as fast as before. The reranker reads the title and the first 800 characters of the body. The first reranked search loads the model (about 5 seconds), and the next ones take about 1 to 2 seconds. A search with `rerank=true` needs `uv sync --extra embedding`, also in `lexical` mode. Try it: `curl -s 'http://127.0.0.1:8080/search?query=deploy+to+production&rerank=true'`.
- The lexical part uses `websearch_to_tsquery` and `ts_rank_cd` with the `english` configuration. This is not BM25. An item that has no embedding yet is found only by its words. The search reads the view `items_index` (migration `0010`). The dense part reads `item_embeddings` through its HNSW index (migration `0014`, ADR 0018). It sets `hnsw.ef_search` and `hnsw.iterative_scan` for each search, so the results are approximate: about 99% of the exact top results. The filters (repository, kind, state, labels) are conditions on the columns of `item_embeddings`, which has a copy of the state and the label IDs of each item. A filter that few items pass is served by the btree or the GIN index, and its answer is exact. An `id` is unique only for its `kind`.
- The tests are in `tests/test_search_backend.py` (one contract, run on the fake and on Postgres) and `tests/test_search_api.py`.

To try `/search` from the command line, use `scripts/search-pull-requests.py`. It sends `POST /search` to a running service and prints the results:

```sh
uv run scripts/search-pull-requests.py "retry logic"
uv run scripts/search-pull-requests.py "cache" --repository gitsudo-io/github-repository-indexer --state open --label bug
uv run scripts/search-pull-requests.py "cache" --mode all
```

- Without `--repository`, the search covers all the repositories that the service indexed. Use `--repository owner/name` to search one repository.
- With `--rerank`, the script asks for a reranked search and prints the `rerank_score`. Without it, the script prints the score of the search.
- Without `--mode`, the script uses `hybrid`. `--mode all` runs the three modes, one after the other, so that you can compare them.
- The other options are `--kind`, `--state`, `--label` (can be repeated), `--limit` (5 by default) and `--url` (by default `http://127.0.0.1:INDEXER_PORT`).

### 10.7 Measure the search

`scripts/evaluate-search.py` runs a set of labelled queries on each way of searching (a variant), and prints a Markdown table. It needs the dev database with the pull requests and issues indexed, and the model (`--extra embedding`):

```sh
uv run --extra embedding scripts/evaluate-search.py eval/queries/github-repository-indexer.yaml
uv run --extra embedding scripts/evaluate-search.py eval/queries/github-repository-indexer.yaml --k 3 --variant dense --variant hybrid
```

- A query set is a YAML file in `eval/queries/`. Each query has the pull requests that a person judged relevant: a number (of the `repository` at the top of the file) or `owner/name#number`. The format is described in `indexer.domain.evaluation.parse_query_set`. The set of this repository needs the backfill of `gitsudo-io/github-repository-indexer` and of `yaml-schema/yaml-schema`.
- The table has the recall at `k` (the share of the relevant pull requests in the first `k` results, `--k`, 10 by default), the MRR (the mean of 1 divided by the rank of the first relevant result), and the p50 and p95 time of the search in milliseconds. The time does not include the embedding of the query. The script also prints the size of the two search indexes, and the relevant pull requests that were not found.
- The text is also saved to `tmp/eval-DATE.md`, or to `--output`. `--kind` (`all` by default, `pull_request` or `issue`) selects what is searched.
- Variants are in `VARIANTS` in the script: `lexical`, `dense` and `hybrid` (the three modes of the Postgres backend), and the same three with a reranker: `lexical-rerank`, `dense-rerank` and `hybrid-rerank` (`RerankingSearchBackend`). The time of a `-rerank` variant includes the reranker. A new approach is one more entry that builds a `Variant` (a `SearchBackend` and a mode).
- `--repository OWNER/NAME` searches one repository only. `--sample N` runs N random queries of the set (`--seed` gives the same N again).
- **Compare with GitHub.** GitHub has a semantic search for issues (`search_type=semantic` of `GET /search/issues`). The variants `github-semantic` and `github-hybrid` ask it, with the same labelled queries, so one table shows both. They are not in the default variants, because GitHub gives only 10 of these requests a minute: the script waits 6.5 seconds between two requests, and a set of 20 queries takes about 2 minutes. They need `INDEXER_GITHUB_TOKEN`, `--kind issue` and one repository (`--repository`, or the `repository` of the query set). GitHub has no semantic search for pull requests: it answers with a keyword search, and the adapter stops with an error when that happens. The answers are kept in `tmp/github-search-cache.json`, so a query costs one request only once (`--refresh-github` asks again). The adapter is `SearchBackendGithubAdapter`, and its tests are in `tests/test_search_backend_github.py`:

  ```sh
  uv run --extra embedding scripts/evaluate-search.py eval/queries/yaml-schema-issues.yaml --kind issue --variant hybrid-rerank --variant github-semantic --sample 5 --seed 1
  ```

  GitHub gives the same score (1.0) to every result, so only the order of the results has a meaning.

- A small corpus makes `recall@10` look good: with 19 pull requests, the first 10 results are half of the corpus. Use a small `--k` until the corpus is larger.
- The tests are in `tests/test_evaluation.py`.

### 10.8 Measure the speed of the search

`scripts/benchmark.py` sends `POST /search` requests to a running service, and prints the requests per second and the latency. It does not measure the accuracy (use `scripts/evaluate-search.py` for that, section 10.7).

```sh
uv run scripts/benchmark.py
uv run scripts/benchmark.py --mode hybrid --rerank off --duration 60 --concurrency 8
```

- The service must run (`uvicorn indexer.app:app --port 8080`). The URL is `--url`, or `http://127.0.0.1:INDEXER_PORT`. The service, the models and the script share the computer, so the numbers are for this machine only.
- The script runs each mode (`--mode`: `hybrid`, `lexical`, `dense` or `all`) with each setting of `--rerank` (`off`, `on` or `all`). Each run has a warm-up (`--warmup`, 5 seconds, not counted) and a measurement (`--duration`, 30 seconds), with `--concurrency` requests at the same time (4) and `--limit` results for each search (10) and `--kind` (`all`). A reranked search takes seconds, so use a longer `--duration` for it.
- The queries are the lines of `scripts/benchmark_queries.txt` (`--queries-file`). Each query has 3 words of one pull request of this repository or of `yaml-schema/yaml-schema`, so a lexical search finds results. Every run sends the same queries in the same order. Make the file again with `uv run scripts/make-benchmark-queries.py` when the pull requests change (it reads `INDEXER_DATABASE_URL`; the options are `--count`, `--words`, `--seed`, `--repository` and `--output`).
- The table has the number of requests, the errors, the requests per second, and the mean, p50, p95, p99 and maximum latency in milliseconds. If a request failed, the script lists the queries and the errors under the table.
- Exit code: 0 when it finished, 1 when the service is not reachable, 2 when the arguments are not valid.
- The tests of the query maker are in `tests/test_benchmark_queries.py`.

### 10.9 The reranker

A reranker reads a query and a document together, and gives a score from 0 to 1. It is slower than the embedder but more exact, so use it on a short list of candidates, not on the whole corpus. `/search` uses it when a request has `rerank=true` (section 10.6, ADR 0010). Stage 4.2 and later will use it too.

- The port is `Reranker.score(query, documents)`. It returns one score for each document, in the same order. It does not sort.
- Two adapters run `Qwen/Qwen3-Reranker-0.6B` on this machine: `RerankerMlxAdapter` (MLX, `float16`, only on a Mac with an Apple chip) and `RerankerQwen3Adapter` (PyTorch, `float32`). The embedder has the same pair, `EmbedderMlxAdapter` and `EmbedderQwen3Adapter`. `INDEXER_MODEL_BACKEND` chooses them for the service and the scripts (ADR 0019). The vectors of the two embedders are comparable.
- The rest of this item is true for both. It needs `uv sync --extra embedding`. The first use downloads the model, and it loads on the first call. The model answers `yes` or `no`, and the score is the probability of `yes`. The task text is the argument `task` (the default asks whether two pull requests are related). A document is cut at 1024 tokens; the task and the query are never cut.
- The next times are for PyTorch. On the same laptop, MLX was about 4 times faster.
- On a laptop, 10 titles take about 0.7 to 0.9 seconds, and 10 titles with 800 characters of body take about 2 seconds. `/search` uses a different task text, `SEARCH_TASK` (the query is a phrase, not an item).
- The task asks if two pull requests are related. A plain search phrase against a title gets low scores, but the order is still useful. Use a pull request as the query for the best results.
- The tests are in `tests/test_reranker.py`: one contract, run on `FakeReranker` always and on the real model with `uv run --extra embedding pytest -m slow tests/test_reranker.py`.

### 10.10 Find the issues and pull requests that are related to one of them

`FindRelatedItems` finds the items that are like a given issue or pull request. The route is `GET /find-related/{owner}/{repository}/{number}` (below). The script reads the database directly (the service does not need to run):

```sh
uv run --extra embedding scripts/find-related.py gitsudo-io/github-repository-indexer#28
uv run --extra embedding scripts/find-related.py yaml-schema/yaml-schema#29 --limit 8 --kind pull_request
uv run scripts/find-related.py owner/name#7 --no-rerank   # search order only, no model
```

- `SearchBackend.similar(kind, id)` gives the candidates. It compares the stored embedding of the source (no embedder) with those of the other items, through the HNSW index (ADR 0018), and the score is the cosine similarity. It does not use the words (ADR 0017). A source with no embedding is found by words: the 15 words that it has most often. `word_stats` leaves out a word that only one item has, and a word that is in more than 20% of the items of the repository, if at least 15 words stay. Run `scripts/refresh-word-stats.py` to keep the counts current. It never gives the source itself. `SearchBackend.get(repository, number)` finds the source: a number is an issue or a pull request.
- The service reranks the best `--candidates` (50 by default in the script) with the reranker. The reranker reads the title and the first 800 characters of the body of the source and of each candidate. The script prints the order of the search, and then the order of the reranker.
- By default only the repository of the source is searched, and both kinds. `--any-repository` searches all the indexed repositories. `--kind` and `--state` limit the candidates.
- The time is about 0.1 second for the search. The reranker takes 10 to 20 seconds for 50 candidates on a laptop, and the first run also loads the model. Use fewer candidates (for example `--candidates 20`) when the speed matters.

The route:

```sh
curl 'localhost:8080/find-related/yaml-schema/yaml-schema/29?limit=5'
curl 'localhost:8080/find-related/yaml-schema/yaml-schema/29?kind=pull_request'
curl 'localhost:8080/find-related/yaml-schema/yaml-schema/42?any_repository=true&rerank=false'
```

- Query fields: `kind` (`all` by default, `pull_request` or `issue`), `limit` (1 to 50, default 10), `candidates` (1 to 50, default 20: the number of candidates that the reranker reads), `state` (`open` or `closed`), `any_repository` (default false) and `rerank` (default true).
- The answer has the same fields as `/search` (`kind`, `score`, `rerank_score`, `url`, `snippet`). With `rerank`, the results are in the order of `rerank_score`. It takes a few seconds, and the first call loads the model (about 12 seconds in all on a laptop). With `rerank=false` it takes about 0.1 second.
- 404 when the number is not indexed. 503 when the service has no database.
- The route has its own reranker, with the task "related item". `/search` has another one, with the task "search query". So after a call to each, two models are in memory.

#### Recorded links (ADR 0015)

- The linked items come first, whatever their similarity, and have `link`: `closes` (the source pull request closes this issue), `closed_by` (this pull request closes the source issue) or `relates_to`. The `kind` and `state` fields filter them. A link to another repository is shown.
- A closing keyword in the body of a pull request (`Closes #28`, `fixes owner/name#12`) makes a link, when the pull request targets the default branch. Keywords in code, in HTML comments and in commit messages are not read.
- Links made by hand between a pull request and an issue come from `scripts/backfill.py OWNER/REPO --kind links`, and only with `INDEXER_GITHUB_TOKEN`. The same run reads the `relates_to` links of each issue. With the token it reads 100 items with one GraphQL request, and it waits when the rate limit is reached. It saves a `links` event for each item with a change, as soon as it reads the item.
- The webhook event `issue_relates_to` keeps the `relates_to` links current. Turn on this event in the webhook settings. A delivery for two repositories has only one of the issues and is ignored: backfill records that link.
- The job kind `links` records these two events. The service needs no GitHub token.
- The links are in `item_links`. `uv run scripts/rebuild-tables.py --table links` makes them again from the events (`pull_request`, `issue_relates_to` and `links`).

#### The golden dataset of links

`eval/links/*.yaml` has the links that GitHub records for a public repository. `uv run scripts/export-links.py OWNER/REPO` writes the file (it needs `INDEXER_GITHUB_TOKEN`). To measure how well the similarity search finds these pairs, without the boost of the recorded links:

```sh
uv run --extra embedding scripts/evaluate-related.py eval/links/yaml-schema--yaml-schema.yaml
```

The script gives recall@10 and MRR over both directions of each link, with the reranker off and on. The search covers the repository of the source, and all repositories for a link between two repositories. `uv run scripts/check-repo-has-relationships.py OWNER/REPO` shows whether a repository has links to add, without the database.

#### The stored lists (ADR 0014)

- The default request is: the repository of the source, both kinds, 20 candidates, reranked, the best 10. Its list is stored with the hash of the text of the source. The route uses the stored list only if that hash is the hash of the current text. The response has `cached: true` then. Any other request is computed at once, with `cached: false`.
- When an item is new, or its title or body changed, a job computes its list: `related` for a pull request, `issue_related` for an issue.
- That job then adds a refresh job for each item in the old and the new list. So a new pull request reaches the list of the issue that it fixes, if the issue is in the list of the pull request. A refresh job computes a current list again, and adds no more jobs.
- One new item can cause about 10 to 20 refresh jobs, of about 4 seconds each.
- The tables: `related_items`, and `related_content_hash` and `related_computed_at` in `pull_request_search` and `issue_search`. The titles and the states are read from `items_index` each time. To see what is stored: `SELECT source_kind, count(DISTINCT source_id) FROM related_items GROUP BY 1;` The table `pull_request_related_items` of migration `0007` is not used any more.
- `uv run --extra embedding scripts/compute-related.py` computes the lists that are missing or old. With `--rebuild` it deletes all the lists and computes them again. It takes about 4 seconds for each item.
- A large repository can have many items without a list (for example after a backfill with `INDEXER_JOB_RELATED=false`). These options limit the work to some of them. You can combine them, but you cannot use them with `--rebuild`, because it deletes all the lists. The script prints `[n/total]` for each list, so you can stop it and start it again later: it makes only the lists that are still missing.

  | Option | What it does |
  | --- | --- |
  | `--repository OWNER/NAME` | Only the items of this repository. The script stops with exit code 2 if the repository is not known. |
  | `--item KIND:ID` | Only this item. KIND is `pull_request` or `issue`. ID is the number that GitHub gives to the item (the `key` of a job in the `jobs` table), not the number in the repository. You can use the option more than once. An item that already has a current list is not computed again. An item with no embedding is not computed: the indexer must embed it first. |
  | `--force` | Also compute the items that have a current list, and replace their lists. The other options still limit the items. Unlike `--rebuild`, it does not delete a list first, so an item that fails keeps its old list. Use it after you change the reranker or the number of candidates, for only some items. |
  | `--after TIME`, `--before TIME` | Only the items that were created after or before TIME. The time itself is not included. The time is the creation time on GitHub (`created_at`), not the time of the last update. |
  | `--first N`, `--last N` | Only the N oldest or the N newest items of those that are left. You can use only one of them. They work after `--after` and `--before`. |
  | `--direction forward\|backward` | The order of the work. `forward` (the default) goes from the oldest item to the newest. `backward` goes from the newest to the oldest, so the recent items get their lists first. It does not choose which items the script keeps. |

  TIME is a whole number of seconds since the epoch (a text of digits only is always read this way), or an ISO 8601 text such as `2026-12-01`, `2026-12-01T08:30:00Z` or `2026-12-01T08:30:00+02:00`. With no time zone, the time is UTC. Examples:

  ```sh
  # The lists of one repository, the newest items first
  uv run --extra embedding scripts/compute-related.py --repository astral-sh/uv --direction backward

  # Two items, for example the pull requests whose related jobs failed
  uv run --extra embedding scripts/compute-related.py --item pull_request:5918758250 --item pull_request:5918758449

  # The 100 newest items that were created in 2026, from the oldest of them to the newest
  uv run --extra embedding scripts/compute-related.py --after 2026-01-01 --last 100
  ```

### 10.11 The golden dataset of duplicates

`eval/duplicates/*.parquet` has the pairs of a public repository where one item is a duplicate of another. The file is the ground truth for the evaluation of a later "find possible duplicates" feature. Nothing in the service uses it yet. The script `scripts/export-duplicates.py OWNER/REPO` writes it. It needs `INDEXER_GITHUB_TOKEN`, and it does not print it. It refuses a private repository.

```sh
uv run scripts/export-duplicates.py astral-sh/uv
```

The file is Parquet. The repository is in the metadata of the file (`repository`, with a `note`). Each row has the text columns `source`, `target`, `origin` and `certainty`. Look at the file with `datu head eval/duplicates/astral-sh--uv.parquet`. `datu` does not show the metadata yet: read it with `pyarrow` (`pq.read_schema(path).metadata`). `source` is the duplicate. `target` is the item that it repeats: a number (of the repository in the metadata), or `owner/name#number` for another repository.

- `origin` is `github` (the item is closed as a duplicate, and GitHub says which item it repeats), `body` (the text of the item says it) or `comment` (the text of a comment says it).
- `certainty` is `confirmed` for a clear statement ("duplicate of #12", or "this is the same as #12" in an issue), and `possible` when the text is not sure ("possibly a duplicate of"). Read the `possible` pairs before you use them as truth.
- The script searches GitHub for items with the mark, the label `duplicate`, or the words "duplicate" or "dupe" in the body or a comment. An item that these searches do not find is not in the file. GitHub search gives only 1,000 results for each query, so a big repository can have pairs that are missing.
- `read_parquet` in the script reads the file back. The code that checks the rows is in `src/indexer/domain/golden_duplicates.py`. The tests are in `tests/test_golden_duplicates.py`.

### 10.12 The labelled items

The labelled items are the data for a later label classifier (a service or a GitHub Action that suggests labels). Nothing in the service uses them yet. One script writes the full data from the database, and one draws a small sample for the repository.

```sh
uv run scripts/export-labels.py
uv run scripts/sample-labels.py tmp/labels/astral-sh--uv.eval.parquet
```

`scripts/export-labels.py` reads `INDEXER_DATABASE_URL`. For each repository, it writes `OWNER--REPO.train.parquet` and `OWNER--REPO.eval.parquet` in `tmp/labels/`. This folder is in `.gitignore`, because the files are big (about 9 MB in total for the repositories that we have now). Use `--output` for another folder, and `--eval-percent` for another share of eval items (the default is 20).

- One row is one issue or pull request, with the columns `kind`, `number`, `html_url`, `title`, `body`, `state` and `labels` (a list of names).
- The repository is not a column. It is in the metadata of the file (`repository`), and the key `split` has `train` or `eval`. `datu` does not show the metadata yet: read it with `pyarrow` (`pq.read_schema(path).metadata`).
- The labels include the ones that GitHub creates by default. An item with no label has an empty list. It can be a negative example, or an item that nobody labelled.
- The split uses a hash of the ID of the repository, the kind and the number. A new run keeps each item in the same file, also after GitHub renames the repository.
- Each repository has its own labels, so train and evaluate one repository at a time.

`scripts/sample-labels.py` takes an eval file, never a train file. It writes `eval/labels/OWNER--REPO.sample.parquet`, with the metadata `split` set to `sample`. The repository has `eval/labels/astral-sh--uv.sample.parquet`.

- First, each label of the eval file gets at least 3 items (`--min-per-label`), or all its items if it has fewer. The script takes the smallest items first.
- Then it adds random items until the text of the sample (URL, title, body and labels) reaches 1,000,000 bytes (`--budget`). A random item has at most 6,000 bytes (`--max-item`). The sample thus has more short items than the full data.
- The seed is fixed: the same input gives the same sample. A new export from a database that changed gives another sample.
- A label that has no item in the eval file is not in the sample.

The tests of the query and of the split are in `tests/test_export_labels.py`. `scripts/sample-labels.py` has no tests.
