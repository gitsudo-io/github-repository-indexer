"""The SQL that writes the owner, the repository and the labels of an event.

Every event type (`pull_request`, `issues`) has these three. The jobs and the rebuild script use
this SQL for all of them, so they write the same rows.
"""

from datetime import datetime
from typing import Protocol

from indexer.domain.event_fields import LabelSnapshot


class RepositoryFields(Protocol):
    """What a snapshot must have for these statements. Each snapshot type has it.

    The fields are read-only (properties), because the snapshots are frozen dataclasses.
    """

    @property
    def owner_id(self) -> int: ...
    @property
    def owner_name(self) -> str: ...
    @property
    def owner_type(self) -> str: ...
    @property
    def repository_id(self) -> int: ...
    @property
    def repository_name(self) -> str: ...
    @property
    def repository_description(self) -> str | None: ...
    @property
    def repository_visibility(self) -> str: ...
    @property
    def updated_at(self) -> datetime: ...


# Each upsert has the same rule: a row changes only if the time of the event is not older than
# the time of the row. Then the result does not depend on the order of the events, and no lock
# is needed. The row count is 0 when the event was older.
UPSERT_OWNER = """
INSERT INTO repository_owners (id, name, type, updated_at) VALUES (%s, %s, %s, %s)
ON CONFLICT (id) DO UPDATE SET
    name = EXCLUDED.name,
    type = EXCLUDED.type,
    updated_at = EXCLUDED.updated_at
WHERE EXCLUDED.updated_at >= repository_owners.updated_at
"""

UPSERT_REPOSITORY = """
INSERT INTO repositories (id, owner_id, name, description, visibility, updated_at)
VALUES (%s, %s, %s, %s, %s, %s)
ON CONFLICT (id) DO UPDATE SET
    owner_id = EXCLUDED.owner_id,
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    visibility = EXCLUDED.visibility,
    updated_at = EXCLUDED.updated_at
WHERE EXCLUDED.updated_at >= repositories.updated_at
"""

# A label has no time of its own. It gets the `updated_at` of the item in the event, so
# the rule is the same as for the other tables.
UPSERT_LABEL = """
INSERT INTO labels (id, repository_id, name, color, description, updated_at)
VALUES (%s, %s, %s, %s, %s, %s)
ON CONFLICT (id) DO UPDATE SET
    repository_id = EXCLUDED.repository_id,
    name = EXCLUDED.name,
    color = EXCLUDED.color,
    description = EXCLUDED.description,
    updated_at = EXCLUDED.updated_at
WHERE EXCLUDED.updated_at >= labels.updated_at
"""


def owner_params(snapshot: RepositoryFields) -> tuple:
    return (snapshot.owner_id, snapshot.owner_name, snapshot.owner_type, snapshot.updated_at)


def repository_params(snapshot: RepositoryFields) -> tuple:
    return (
        snapshot.repository_id,
        snapshot.owner_id,
        snapshot.repository_name,
        snapshot.repository_description,
        snapshot.repository_visibility,
        snapshot.updated_at,
    )


def label_params(snapshot: RepositoryFields, label: LabelSnapshot) -> tuple:
    return (
        label.id,
        snapshot.repository_id,
        label.name,
        label.color,
        label.description,
        snapshot.updated_at,
    )
