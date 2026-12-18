"""`WordStats` adapter that counts with `ts_stat` of Postgres."""

from typing import LiteralString

import psycopg

from indexer.ports.word_stats import RefreshedRepository

REPOSITORIES: LiteralString = """
SELECT r.id, o.name || '/' || r.name
FROM repositories r
JOIN repository_owners o ON o.id = r.owner_id
WHERE %(repository)s::text IS NULL OR lower(o.name || '/' || r.name) = lower(%(repository)s)
ORDER BY 2
"""

DOCUMENTS: LiteralString = """
INSERT INTO word_stats_repositories (repository_id, documents)
SELECT %(id)s, (SELECT count(*) FROM pull_requests WHERE repository_id = %(id)s)
             + (SELECT count(*) FROM issues WHERE repository_id = %(id)s)
ON CONFLICT (repository_id) DO UPDATE SET documents = excluded.documents, refreshed_at = now()
RETURNING documents
"""

# `ts_stat` takes its query as text. `format` puts the ID into it, as a number.
WORDS: LiteralString = """
INSERT INTO word_stats (repository_id, word, ndoc, nentry)
SELECT %(id)s, word, ndoc, nentry
FROM ts_stat(format(
    'SELECT tsv FROM pull_requests WHERE repository_id = %%1$s '
    'UNION ALL SELECT tsv FROM issues WHERE repository_id = %%1$s',
    %(id)s::bigint))
"""


class WordStatsPostgresAdapter:
    """Each repository is counted in its own transaction, so a reader never sees half a count."""

    def __init__(self, connection: psycopg.Connection) -> None:
        """The connection must be in autocommit mode."""
        self._connection = connection

    def refresh(self, repository: str | None = None) -> list[RefreshedRepository]:
        found = self._connection.execute(REPOSITORIES, {"repository": repository}).fetchall()
        refreshed: list[RefreshedRepository] = []
        for repository_id, name in found:
            params = {"id": repository_id}
            with self._connection.transaction():
                # The upsert comes first: its row lock makes two refreshes run one at a time.
                row = self._connection.execute(DOCUMENTS, params).fetchone()
                self._connection.execute(
                    "DELETE FROM word_stats WHERE repository_id = %(id)s", params
                )
                words = self._connection.execute(WORDS, params).rowcount
            assert row is not None
            refreshed.append(RefreshedRepository(name, row[0], words))
        return refreshed
