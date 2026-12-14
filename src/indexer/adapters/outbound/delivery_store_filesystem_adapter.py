"""`DeliveryStore` adapter that saves each delivery as files in a folder."""

import asyncio
import json
from pathlib import Path

from indexer.domain.delivery import Delivery


class DeliveryStoreFileSystemAdapter:
    """Saves a delivery to `{root}/{target_id}/deliveries/`.

    A body that is JSON is split off. `{delivery_id}` then has the headers only (one
    `name: value` line each), and `{delivery_id}.json` has the body, pretty printed. If the
    body is not JSON, `{delivery_id}` has everything: the headers, a blank line, and the body
    as received.
    """

    def __init__(self, root: Path) -> None:
        self._root = root

    async def save(self, delivery: Delivery) -> list[str]:
        paths = await asyncio.to_thread(self._save, delivery)
        return [str(path) for path in paths]

    def _save(self, delivery: Delivery) -> list[Path]:
        folder = self._root / delivery.target_id / "deliveries"
        folder.mkdir(parents=True, exist_ok=True)
        headers = "".join(f"{name}: {value}\n" for name, value in delivery.headers.items())
        path = folder / delivery.delivery_id
        json_path = folder / f"{delivery.delivery_id}.json"
        try:
            text = json.dumps(json.loads(delivery.body), indent=2)
        except ValueError:
            body = delivery.body.decode("utf-8", errors="replace")
            path.write_text(f"{headers}\n{body}\n")
            json_path.unlink(missing_ok=True)  # an earlier delivery with this ID had JSON
            return [path]
        path.write_text(headers)
        json_path.write_text(text + "\n")
        return [path, json_path]
