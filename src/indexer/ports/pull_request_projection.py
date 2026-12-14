"""The `PullRequestProjection` port: the tables that are made from `pull_request` events."""

from typing import Protocol

from indexer.domain.pull_request_snapshot import PullRequestSnapshot


class PullRequestProjection(Protocol):
    """Writes what a `pull_request` event says into the tables of the data model.

    An adapter matches this port by its shape: it does not need to inherit from it.
    """

    async def apply(self, snapshot: PullRequestSnapshot) -> bool:
        """Apply the snapshot, and say if it was applied.

        The events can arrive in any order, and GitHub can send one again. So an adapter must:

        - change the pull request, its repository and its owner only if the `updated_at` of the
          snapshot is not older than the one that each of them has already. A repository is
          shared by many pull requests, so each one needs its own time.
        - return False when the pull request that it has is newer than the snapshot, and True
          when it applied the snapshot.
        - give the same result when it applies the same snapshots again, in any order.
        """
        ...
