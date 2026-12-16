"""`DeliveryStore` adapter that saves each delivery as files in a folder."""

import asyncio
import json
import time
from collections.abc import Callable
from pathlib import Path

from indexer.domain.delivery import Delivery

# The folder of each event type that we classify. Every other event goes to `OTHER_FOLDER`.
EVENT_FOLDERS = {
    "pull_request": "pull_requests",
    "issues": "issues",
    "push": "push",
    "label": "labels",
}
OTHER_FOLDER = "other"
ACTION_EVENTS = {"pull_request", "issues"}
"""The events that have a folder for each action inside the folder of the event."""


def now_ms() -> int:
    """The time now, as milliseconds since the Unix epoch."""
    return time.time_ns() // 1_000_000


class DeliveryStoreFileSystemAdapter:
    """Saves a delivery to `{root}/{target_id}/deliveries/`, in a folder for its kind.

    The kind comes from the `X-GitHub-Event` header, and for a pull request or an issue also
    from the `"action"` of the payload:

    - `pull_request` goes to `deliveries/pull_requests/{action}/`, for example `.../opened/`.
      Without a usable action it goes to `deliveries/pull_requests/`.
    - `issues` goes to `deliveries/issues/{action}/` in the same way.
    - `push` goes to `deliveries/push/`.
    - `label` (a label of a repository was made, changed or deleted) goes to `deliveries/labels/`.
      The action stays in the body: only a pull request and an issue have an action folder.
    - Any other event goes to `deliveries/other/`.

    The name of the files is the time of the save, in milliseconds since the Unix epoch
    (`{ms}`). A body that is JSON is split off. `{ms}` then has the headers only (one
    `name: value` line each), and `{ms}.json` has the body, pretty printed. If the body is not
    JSON, `{ms}` has everything: the headers, a blank line, and the body as received.

    Each save makes new files. A redelivery has the same delivery ID, and it is kept as
    another entry. The delivery ID is in the `x-github-delivery` header of the first file. If
    a file with that millisecond exists already, the adapter uses the next millisecond.
    """

    def __init__(self, root: Path, clock: Callable[[], int] = now_ms) -> None:
        self._root = root
        self._clock = clock

    async def save(self, delivery: Delivery) -> list[str]:
        paths = await asyncio.to_thread(self._save, delivery)
        return [str(path) for path in paths]

    def _folder(self, delivery: Delivery) -> Path:
        folder = self._root / delivery.target_id / "deliveries"
        folder /= EVENT_FOLDERS.get(delivery.event or "", OTHER_FOLDER)
        if delivery.event in ACTION_EVENTS and delivery.action is not None:
            folder /= delivery.action
        return folder

    def _save(self, delivery: Delivery) -> list[Path]:
        folder = self._folder(delivery)
        folder.mkdir(parents=True, exist_ok=True)
        headers = "".join(f"{name}: {value}\n" for name, value in delivery.headers.items())
        try:
            text = json.dumps(json.loads(delivery.body), indent=2) + "\n"
        except ValueError:
            body = delivery.body.decode("utf-8", errors="replace")
            text = None
            content = f"{headers}\n{body}\n"
        else:
            content = headers
        ms = self._clock()
        while True:
            path = folder / str(ms)
            try:
                with path.open("x") as file:  # "x" fails if the file exists: nobody else has it
                    file.write(content)
            except FileExistsError:
                ms += 1
                continue
            break
        if text is None:
            return [path]
        json_path = folder / f"{ms}.json"
        json_path.write_text(text)
        return [path, json_path]
