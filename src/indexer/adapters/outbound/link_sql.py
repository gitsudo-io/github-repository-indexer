"""The SQL that writes `item_links`. The projection and the rebuild script use it."""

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
