"""A repository on GitHub."""

from dataclasses import dataclass

from indexer.domain.organization import Organization


@dataclass(frozen=True)
class Repository:
    """A repository.

    `id` is the permanent numeric ID that GitHub gives to the repository (`repository.id`
    in every webhook payload). It stays the same when the repository is renamed or moved
    to another owner, so it is the key. `name` and `owner` are the current values and
    can change.
    """

    id: int
    owner: Organization
    name: str

    @property
    def full_name(self) -> str:
        """The current `{owner}/{name}`. Do not use it as a key."""
        return f"{self.owner.login}/{self.name}"
