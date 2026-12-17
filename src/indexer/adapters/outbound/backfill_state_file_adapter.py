"""`BackfillState` adapter that keeps each position in a JSON file."""

import json
from dataclasses import asdict
from pathlib import Path

from indexer.ports.backfill_state import BackfillPosition
from indexer.ports.github_client import ListName


class BackfillStateFileAdapter:
    """One file for each list: `{folder}/backfill-{name}-{owner}--{repository}.json`.

    A file is written through a temporary file, so a crash never leaves half a file. It is meant
    for one process at a time.
    """

    def __init__(self, folder: Path) -> None:
        self._folder = folder

    def load(self, owner: str, repository: str, name: ListName) -> BackfillPosition:
        path = self._path(owner, repository, name)
        if not path.exists():
            return BackfillPosition()
        return BackfillPosition(**json.loads(path.read_text(encoding="utf-8")))

    def save(self, owner: str, repository: str, name: ListName, position: BackfillPosition) -> None:
        path = self._path(owner, repository, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(asdict(position)), encoding="utf-8")
        temporary.replace(path)

    def _path(self, owner: str, repository: str, name: ListName) -> Path:
        return self._folder / f"backfill-{name}-{owner.lower()}--{repository.lower()}.json"
