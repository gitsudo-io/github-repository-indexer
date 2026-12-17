"""The SQL that writes `item_links`. The projections and the rebuild script use it."""

from datetime import datetime

from indexer.domain.link_event import LinkChange, LinkPair
from indexer.domain.pull_request_snapshot import PullRequestSnapshot

DELETE_BODY_LINKS = """
DELETE FROM item_links
WHERE repository_id = %s AND number = %s AND type = 'closes' AND origin = 'body'
"""

INSERT_BODY_LINK = """
INSERT INTO item_links
    (repository_id, number, type, target_repository, target_number, origin, updated_at)
VALUES (%s, %s, 'closes', %s, %s, 'body', %s)
"""


def body_link_key(snapshot: PullRequestSnapshot) -> tuple[int, int]:
    """The parameters of `DELETE_BODY_LINKS`."""
    return snapshot.repository_id, snapshot.number


def body_link_params(snapshot: PullRequestSnapshot) -> list[tuple[object, ...]]:
    """The parameters of `INSERT_BODY_LINK`, one for each issue that the body closes."""
    return [
        (snapshot.repository_id, snapshot.number, repository, number, snapshot.updated_at)
        for repository, number in snapshot.closes
    ]


# A link that GitHub records changes only when the change is not older than the row.
REMOVE_GITHUB_LINKS = """
UPDATE item_links SET removed = true, updated_at = %(at)s
WHERE repository_id = %(repository_id)s AND number = %(number)s AND type = %(type)s
  AND origin = 'github' AND updated_at <= %(at)s
"""

UPSERT_GITHUB_LINK = """
INSERT INTO item_links
    (repository_id, number, type, target_repository, target_number, origin, updated_at, removed)
VALUES (%(repository_id)s, %(number)s, %(type)s, %(target_repository)s, %(target_number)s,
        'github', %(at)s, %(removed)s)
ON CONFLICT (repository_id, number, type, target_repository, target_number, origin)
DO UPDATE SET removed = excluded.removed, updated_at = excluded.updated_at
WHERE item_links.updated_at <= excluded.updated_at
"""


def link_statements(change: LinkChange, at: datetime) -> list[tuple[str, dict[str, object]]]:
    """The statements (SQL, parameters) that record a change that was received at `at`."""
    if isinstance(change, LinkPair):
        # "Relates to" goes both ways, so both rows change.
        pairs = (
            (change.number, change.related_number),
            (change.related_number, change.number),
        )
        return [
            (
                UPSERT_GITHUB_LINK,
                {
                    "repository_id": change.repository_id,
                    "number": number,
                    "type": "relates_to",
                    "target_repository": change.repository,
                    "target_number": target,
                    "at": at,
                    "removed": change.removed,
                },
            )
            for number, target in pairs
        ]
    source = {
        "repository_id": change.repository_id,
        "number": change.number,
        "type": change.type.value,
        "at": at,
    }
    return [
        (REMOVE_GITHUB_LINKS, source),
        *(
            (
                UPSERT_GITHUB_LINK,
                {**source, "target_repository": r, "target_number": n, "removed": False},
            )
            for r, n in change.targets
        ),
    ]
