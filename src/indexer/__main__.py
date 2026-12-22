"""Run the application: `uv run indexer` or `uv run python -m indexer`."""

import uvicorn

from indexer.config import get_settings
from indexer.logs import uvicorn_log_config


def main() -> None:
    settings = get_settings()
    uvicorn.run(
        "indexer.app:app",
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level,
        log_config=uvicorn_log_config(),
    )


if __name__ == "__main__":
    main()
