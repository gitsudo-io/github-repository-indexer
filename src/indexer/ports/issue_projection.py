"""The `IssueProjection` port: the tables that are made from `issues` events."""

from typing import Protocol

from indexer.domain.issue_snapshot import IssueSnapshot


class IssueProjection(Protocol):
    """Writes what an `issues` event says into the tables of the data model.

    An adapter matches this port by its shape: it does not need to inherit from it.
    """

    async def apply(self, snapshot: IssueSnapshot) -> bool:
        """Apply the snapshot, and say if it was applied.

        The events can arrive in any order, and GitHub can send one again. So an adapter must:

        - change the issue, its repository and its owner only if the `updated_at` of the
          snapshot is not older than the one that each of them has already. A repository is
          shared by many issues and pull requests, so each one needs its own time.
        - return False when the issue that it has is newer than the snapshot, and True when it
          applied the snapshot.
        - give the same result when it applies the same snapshots again, in any order.
        """
        ...
