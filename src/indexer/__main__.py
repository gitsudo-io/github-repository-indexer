"""Run the application: `uv run indexer` or `uv run python -m indexer`."""

import uvicorn

from indexer.config import get_settings


def main() -> None:
    settings = get_settings()
    uvicorn.run(
        "indexer.app:app",
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level,
    )


if __name__ == "__main__":
    main()
