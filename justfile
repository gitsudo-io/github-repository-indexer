set shell := ["bash", "-cu"]

# List the commands.
default:
    @just --list

# Run the service with reload. Every log line has a time. The log goes to the screen and is added to tmp/uvicorn.log. Stop the service before you switch branches.
dev port="8081":
    mkdir -p tmp
    unset VIRTUAL_ENV; \
    envrc=.envrc; [ -f "$envrc" ] || envrc="$(git rev-parse --git-common-dir)/../.envrc"; \
    set -a; source "$envrc"; set +a; \
    PYTHONUNBUFFERED=1 uv run uvicorn indexer.app:app --reload --reload-dir src --port {{ port }} --log-config {{ justfile_directory() }}/scripts/uvicorn-log.json 2>&1 | tee -a tmp/uvicorn.log

# Start Postgres with pgvector.
up:
    podman compose up -d

# Stop Postgres. The data stays in the volume.
down:
    podman compose down

# Apply the new SQL files of db/migrations/.
migrate:
    uv run scripts/migrate-db.py

# Run all checks: lint, format check, type check and the fast tests.
check: lint format-check typecheck test

# Lint the code with ruff.
lint:
    uv run ruff check

# Format the code with ruff. This changes the files.
format:
    uv run ruff format

# Check the format with ruff.
format-check:
    uv run ruff format --check

# Check the types with pyright.
typecheck:
    uv run pyright

# Run the fast tests. Add arguments, for example `just test -m slow`.
test *args:
    uv run --extra embedding --inexact pytest -q {{ args }}
