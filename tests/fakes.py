"""Fakes of the ports, for tests. They keep everything in memory."""

import asyncio
import hashlib
import math
import threading
from collections.abc import AsyncGenerator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from indexer.domain.backfill_job import BackfillJob, BackfillProgress, BackfillRequest
from indexer.domain.delivery import Delivery
from indexer.domain.issue_search import IndexableIssue
from indexer.domain.issue_snapshot import IssueSnapshot
from indexer.domain.job import MAX_ATTEMPTS, MAX_DELAY, BatchResult, Job
from indexer.domain.pull_request_search import IndexablePullRequest
from indexer.domain.pull_request_snapshot import PullRequestSnapshot
from indexer.domain.search import ItemKind, LinkType, SearchFilters, SearchHit, SearchMode
from indexer.ports.job_handler import JobHandler
from indexer.ports.job_queue import JobQueue
from indexer.ports.job_runner import JobRunnerSettings
from indexer.ports.related_items_store import PendingSelection, StoredRelated


class InMemoryDeliveryStore:
    """A `DeliveryStore` that keeps the deliveries in a list."""

    def __init__(self) -> None:
        self.deliveries: list[Delivery] = []
        self.jobs: list[tuple[str, int]] = []

    async def save(self, delivery: Delivery) -> list[str]:
        self.deliveries.append(delivery)
        return [f"memory:{delivery.target_id}/{len(self.deliveries)}"]

    @property
    def job_keys(self) -> list[int]:
        """The keys of the jobs that were saved, in order."""
        return [key for _, key in self.jobs]

    async def save_with_job(self, delivery: Delivery, kind: str, key: int) -> list[str]:
        """Make this fake a `DeliveryStoreWithJobs` too. It records the jobs in `jobs`."""
        self.jobs.append((kind, key))
        return await self.save(delivery)

    async def get(self, delivery_id: str) -> Delivery | None:
        """Make this fake a `DeliveryReader` too. It gives the first delivery with this ID."""
        return next((d for d in self.deliveries if d.delivery_id == delivery_id), None)


class InMemoryPullRequestProjection:
    """A `PullRequestProjection` that keeps the newest snapshot of each pull request."""

    def __init__(self) -> None:
        self.pull_requests: dict[int, PullRequestSnapshot] = {}

    async def apply(self, snapshot: PullRequestSnapshot) -> bool:
        current = self.pull_requests.get(snapshot.pull_request_id)
        if current is not None and current.updated_at > snapshot.updated_at:
            return False
        self.pull_requests[snapshot.pull_request_id] = snapshot
        return True


class InMemoryIssueProjection:
    """An `IssueProjection` that keeps the newest snapshot of each issue."""

    def __init__(self) -> None:
        self.issues: dict[int, IssueSnapshot] = {}

    async def apply(self, snapshot: IssueSnapshot) -> bool:
        current = self.issues.get(snapshot.issue_id)
        if current is not None and current.updated_at > snapshot.updated_at:
            return False
        self.issues[snapshot.issue_id] = snapshot
        return True


class HashEmbedder:
    """An `Embedder` that makes a vector from the words of a text, with no model.

    Each word adds to one place of the vector, chosen by a hash of the word. So texts that share
    words have vectors that are close, and the same text always gives the same vector. A query
    has a prefix, as with a real model, so its vector is not the vector of the same document.
    """

    def __init__(self, dimensions: int = 64) -> None:
        self._dimensions = dimensions

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]

    async def embed_queries(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(f"query {text}") for text in texts]

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * self._dimensions
        for word in text.lower().split() or [""]:
            digest = hashlib.sha256(word.encode()).digest()
            vector[int.from_bytes(digest[:4]) % self._dimensions] += 1.0
        length = math.sqrt(sum(value * value for value in vector))
        return [value / length for value in vector]


class FakeReranker:
    """A `Reranker` that scores the share of the query words that the document has. No model."""

    async def score(self, query: str, documents: Sequence[str]) -> list[float]:
        words = set(query.lower().split())
        if not words:
            return [0.0 for _ in documents]
        return [len(words & set(document.lower().split())) / len(words) for document in documents]


class InMemoryPullRequestSearchIndex:
    """A `PullRequestSearchIndex` over a dict of pull requests, with no database.

    Change `pull_requests` to act like an edit of a pull request. `indexed` keeps the last
    text and vector of each pull request that `save` got.
    """

    def __init__(self, source: InMemoryPullRequestProjection | None = None) -> None:
        """With a `source`, the pull requests are the ones that the projection holds."""
        self._source = source
        self._pull_requests: dict[int, IndexablePullRequest] = {}
        self.indexed: dict[int, tuple[IndexablePullRequest, list[float]]] = {}

    @property
    def pull_requests(self) -> dict[int, IndexablePullRequest]:
        if self._source is None:
            return self._pull_requests
        return {
            id_: IndexablePullRequest(id_, snapshot.title, snapshot.body)
            for id_, snapshot in self._source.pull_requests.items()
        }

    @pull_requests.setter
    def pull_requests(self, value: dict[int, IndexablePullRequest]) -> None:
        self._pull_requests = value

    async def stale(self, limit: int) -> list[IndexablePullRequest]:
        stale = [
            item
            for id_, item in sorted(self.pull_requests.items())
            if id_ not in self.indexed or self.indexed[id_][0] != item
        ]
        return stale[:limit]

    async def stale_for(self, pull_request_ids: Sequence[int]) -> list[IndexablePullRequest]:
        wanted = set(pull_request_ids)
        return [
            item
            for item in await self.stale(len(self.pull_requests))
            if item.pull_request_id in wanted
        ]

    async def save(
        self, items: Sequence[IndexablePullRequest], vectors: Sequence[Sequence[float]]
    ) -> None:
        for item, vector in zip(items, vectors, strict=True):
            self.indexed[item.pull_request_id] = (item, list(vector))


class InMemoryIssueSearchIndex:
    """An `IssueSearchIndex` over a dict of issues, with no database.

    With a `source`, the issues are the ones that the projection holds. `indexed` keeps the last
    text and vector of each issue that `save` got.
    """

    def __init__(self, source: InMemoryIssueProjection | None = None) -> None:
        self._source = source
        self._issues: dict[int, IndexableIssue] = {}
        self.indexed: dict[int, tuple[IndexableIssue, list[float]]] = {}

    @property
    def issues(self) -> dict[int, IndexableIssue]:
        if self._source is None:
            return self._issues
        return {
            id_: IndexableIssue(id_, snapshot.title, snapshot.body)
            for id_, snapshot in self._source.issues.items()
        }

    @issues.setter
    def issues(self, value: dict[int, IndexableIssue]) -> None:
        self._issues = value

    async def stale(self, limit: int) -> list[IndexableIssue]:
        stale = [
            item
            for id_, item in sorted(self.issues.items())
            if id_ not in self.indexed or self.indexed[id_][0] != item
        ]
        return stale[:limit]

    async def stale_for(self, issue_ids: Sequence[int]) -> list[IndexableIssue]:
        wanted = set(issue_ids)
        return [item for item in await self.stale(len(self.issues)) if item.issue_id in wanted]

    async def save(
        self, items: Sequence[IndexableIssue], vectors: Sequence[Sequence[float]]
    ) -> None:
        for item, vector in zip(items, vectors, strict=True):
            self.indexed[item.issue_id] = (item, list(vector))


@dataclass
class _JobRow:
    id: int
    kind: str
    key: int
    delivery_id: str | None
    payload: dict[str, Any] | None
    status: str = "pending"  # pending, running, done or failed
    attempts: int = 0
    run_after: datetime | None = None
    lease_until: datetime | None = None
    last_error: str | None = None


class InMemoryJobQueue:
    """A `JobQueue` that keeps the jobs in a dict. It follows the rules of the port."""

    def __init__(self, max_attempts: int = MAX_ATTEMPTS) -> None:
        self._max_attempts = max_attempts
        self._rows: dict[int, _JobRow] = {}
        self._last_id = 0
        self._lock = threading.RLock()  # the runner calls the queue from many threads

    def statuses(self) -> dict[int, str]:
        """The status of each job, for the tests."""
        with self._lock:
            return {row.id: row.status for row in self._rows.values()}

    def enqueue(
        self,
        kind: str,
        key: int,
        *,
        delivery_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> int:
        with self._lock:
            wanted = None if payload is None else dict(payload)
            for row in self._rows.values():
                if self._is_pending_copy(row, kind, key, delivery_id, wanted):
                    row.run_after = datetime.now(UTC)
                    return row.id
            self._last_id += 1
            row = _JobRow(
                id=self._last_id,
                kind=kind,
                key=key,
                delivery_id=delivery_id,
                payload=None if payload is None else dict(payload),
            )
            row.run_after = datetime.now(UTC)
            self._rows[row.id] = row
            return row.id

    def claim(self, max_keys: int, lease: timedelta) -> list[Job]:
        with self._lock:
            return self._claim(max_keys, lease)

    def _claim(self, max_keys: int, lease: timedelta) -> list[Job]:
        now = datetime.now(UTC)
        for row in self._rows.values():
            if self._lease_ended(row, now) and row.attempts >= self._max_attempts:
                row.status = "failed"
        busy = {
            (row.kind, row.key)
            for row in self._rows.values()
            if row.status == "running" and not self._lease_ended(row, now)
        }
        ready = [
            row
            for row in self._rows.values()
            if (row.kind, row.key) not in busy
            and (
                (row.status == "pending" and row.run_after is not None and row.run_after <= now)
                or self._lease_ended(row, now)
            )
        ]
        keys = list(dict.fromkeys((row.kind, row.key) for row in ready))[:max_keys]
        claimed = [row for row in ready if (row.kind, row.key) in keys]
        for row in claimed:
            row.status = "running"
            row.attempts += 1
            row.lease_until = now + lease
        return [
            Job(row.id, row.kind, row.key, row.delivery_id, row.payload, row.attempts)
            for row in claimed
        ]

    def errors(self) -> dict[int, str | None]:
        """The last error of each job, for the tests."""
        with self._lock:
            return {row.id: row.last_error for row in self._rows.values()}

    def complete(self, jobs: Sequence[Job]) -> None:
        with self._lock:
            for job in jobs:
                if self._claimed(job) is not None:
                    del self._rows[job.id]

    def release(self, jobs: Sequence[Job], delay: timedelta, error: str | None = None) -> None:
        with self._lock:
            now = datetime.now(UTC)
            for job in jobs:
                row = self._claimed(job)
                if row is None:
                    continue
                if any(
                    self._is_pending_copy(other, row.kind, row.key, row.delivery_id, row.payload)
                    for other in self._rows.values()
                ):
                    del self._rows[row.id]
                    continue
                row.last_error = error
                if row.attempts >= self._max_attempts:
                    row.status = "failed"
                else:
                    row.status = "pending"
                    row.run_after = now + min(delay * 2 ** (row.attempts - 1), MAX_DELAY)

    def _claimed(self, job: Job) -> _JobRow | None:
        row = self._rows.get(job.id)
        if row is None or row.status != "running" or row.attempts != job.attempts:
            return None
        return row

    @staticmethod
    def _is_pending_copy(
        row: _JobRow,
        kind: str,
        key: int,
        delivery_id: str | None,
        payload: Mapping[str, Any] | None,
    ) -> bool:
        return row.status == "pending" and (row.kind, row.key, row.delivery_id, row.payload) == (
            kind,
            key,
            delivery_id,
            payload,
        )

    @staticmethod
    def _lease_ended(row: _JobRow, now: datetime) -> bool:
        return row.status == "running" and row.lease_until is not None and row.lease_until <= now


class RecordingRunner:
    """A `JobRunner` that only records its calls."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def start(self) -> None:
        self.calls.append("start")

    def notify(self) -> None:
        self.calls.append("notify")

    def stop(self) -> None:
        self.calls.append("stop")


class InlineJobRunner:
    """A `JobRunner` with no threads: `notify` runs all the waiting jobs, in the caller's thread."""

    def __init__(
        self,
        queue: JobQueue,
        handlers: Mapping[str, JobHandler],
        settings: JobRunnerSettings | None = None,
    ) -> None:
        self._queue = queue
        self._handlers = handlers
        self._settings = settings or JobRunnerSettings()

    def start(self) -> None:
        self.notify()

    def stop(self) -> None:
        pass

    def notify(self) -> None:
        while jobs := self._queue.claim(self._settings.max_keys, self._settings.lease):
            claimed = {job.id: job for job in jobs}
            done: list[int] = []
            failed: list[int] = []
            for kind in dict.fromkeys(job.kind for job in jobs):
                kind_jobs = [job for job in jobs if job.kind == kind]
                try:
                    result = asyncio.run(self._handlers[kind].process(kind_jobs))
                except Exception:
                    result = BatchResult(done=(), failed=tuple(job.id for job in kind_jobs))
                done += result.done
                failed += result.failed
            self._queue.complete([claimed[job_id] for job_id in done])
            self._queue.release([claimed[job_id] for job_id in failed], self._settings.retry_delay)


@dataclass
class _BackfillRow:
    id: int
    request: BackfillRequest
    progress: BackfillProgress = field(default_factory=BackfillProgress)
    status: str = "pending"
    claim: int = 0
    failures: int = 0
    last_error: str | None = None
    run_after: datetime = field(default_factory=lambda: datetime.min.replace(tzinfo=UTC))
    lease_until: datetime = field(default_factory=lambda: datetime.min.replace(tzinfo=UTC))


class InMemoryBackfillQueue:
    """A `BackfillQueue` in a dict. It follows the rules of the port."""

    def __init__(self) -> None:
        self.rows: dict[int, _BackfillRow] = {}
        self._last_id = 0

    async def add(self, request: BackfillRequest) -> tuple[int, bool]:
        def same(other: BackfillRequest) -> bool:
            return replace(other, owner=other.owner.lower(), name=other.name.lower()) == replace(
                request, owner=request.owner.lower(), name=request.name.lower()
            )

        for row in self.rows.values():
            if row.status != "failed" and same(row.request):
                return row.id, False
        self._last_id += 1
        self.rows[self._last_id] = _BackfillRow(self._last_id, request)
        return self._last_id, True

    async def claim(self, lease: timedelta) -> BackfillJob | None:
        now = datetime.now(UTC)
        for row in self.rows.values():
            if row.status == "running" and row.lease_until <= now:
                row.failures += 1
                row.last_error = "the lease ended"
                row.status = "failed" if row.failures >= MAX_ATTEMPTS else "pending"

        def repository(row: _BackfillRow) -> tuple[str, str]:
            return row.request.owner.lower(), row.request.name.lower()

        busy = {repository(row) for row in self.rows.values() if row.status == "running"}
        for row in self.rows.values():
            if row.status == "pending" and row.run_after <= now and repository(row) not in busy:
                row.status = "running"
                row.claim += 1
                row.lease_until = now + lease
                return BackfillJob(row.id, row.request, row.progress, row.claim, row.failures)
        return None

    async def save_progress(
        self, job: BackfillJob, progress: BackfillProgress, lease: timedelta
    ) -> bool:
        row = self._claimed(job)
        if row is None:
            return False
        row.progress, row.failures = progress, 0
        row.lease_until = datetime.now(UTC) + lease
        return True

    async def complete(self, job: BackfillJob) -> None:
        if self._claimed(job) is not None:
            del self.rows[job.id]

    async def release(self, job: BackfillJob, error: str, *, permanent: bool = False) -> None:
        row = self._claimed(job)
        if row is None:
            return
        row.run_after = datetime.now(UTC) + min(timedelta(minutes=1) * 2**row.failures, MAX_DELAY)
        row.failures += 1
        row.last_error = error
        row.status = "failed" if permanent or row.failures >= MAX_ATTEMPTS else "pending"

    async def give_back(self, job: BackfillJob) -> None:
        row = self._claimed(job)
        if row is not None:
            row.status, row.run_after = "pending", datetime.now(UTC)

    def _claimed(self, job: BackfillJob) -> _BackfillRow | None:
        row = self.rows.get(job.id)
        if row is None or row.status != "running" or row.claim != job.claim:
            return None
        return row


class FakeGitHubClient:
    """A `GitHubClient` that gives the pull requests that the test put in `pull_requests`.

    The items must be in the order of the real API: the most recently updated first.
    """

    def __init__(
        self,
        pull_requests: list[dict[str, Any]] | None = None,
        issues: list[dict[str, Any]] | None = None,
        repository: dict[str, Any] | None = None,
    ) -> None:
        self.pull_requests = pull_requests or []
        self.issues = issues or []
        self.repository = repository or {}
        self.manual_links: dict[int, list[tuple[str, int]]] = {}
        self.body_links: dict[int, list[tuple[str, int]]] = {}
        self.related: dict[int, list[tuple[str, int]]] = {}
        self.page_size = 2
        self.calls: list[tuple[str, str, datetime | None]] = []
        self.issue_calls: list[tuple[str, str, datetime | None]] = []

    async def list_closing_links(
        self, owner: str, repository: str, *, manual_only: bool = False
    ) -> AsyncGenerator[tuple[int, list[tuple[str, int]]]]:
        links = self.manual_links if manual_only else {**self.body_links, **self.manual_links}
        for number, targets in links.items():
            yield number, targets

    async def list_issue_relations(
        self, owner: str, repository: str
    ) -> AsyncGenerator[tuple[int, list[tuple[str, int]]]]:
        for issue in self.issues:
            yield issue["number"], self.related.get(issue["number"], [])

    async def list_related_issues(
        self, owner: str, repository: str, number: int
    ) -> list[tuple[str, int]]:
        return self.related.get(number, [])

    async def list_pull_requests(
        self, owner: str, repository: str, *, since: datetime | None = None
    ) -> AsyncGenerator[dict[str, Any]]:
        self.calls.append((owner, repository, since))
        for item in self.pull_requests:
            if since is not None and datetime.fromisoformat(item["updated_at"]) < since:
                return
            yield item

    async def list_issues(
        self, owner: str, repository: str, *, since: datetime | None = None
    ) -> AsyncGenerator[dict[str, Any]]:
        self.issue_calls.append((owner, repository, since))
        for item in self.issues:
            if since is not None and datetime.fromisoformat(item["updated_at"]) < since:
                return
            yield item

    async def get_list_page(
        self,
        owner: str,
        repository: str,
        name: str,
        url: str | None = None,
        *,
        since: datetime | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        items = self.pull_requests if name == "pulls" else self.issues
        if since is not None:
            items = [i for i in items if datetime.fromisoformat(i["updated_at"]) >= since]
        start = int(url or 0)
        end = start + self.page_size
        return items[start:end], str(end) if end < len(items) else None

    async def get_repository(self, owner: str, repository: str) -> dict[str, Any]:
        return self.repository


@dataclass
class SearchDocument:
    """An item in `InMemorySearchBackend`, with the data that the filters use."""

    id: int
    number: int
    title: str
    body: str | None
    state: str
    repository: str
    labels: tuple[str, ...] = ()
    vector: list[float] | None = None
    kind: ItemKind = ItemKind.PULL_REQUEST

    @property
    def key(self) -> tuple[ItemKind, int]:
        return self.kind, self.id


class InMemorySearchBackend:
    """A `SearchBackend` over a list of documents, with no database.

    It follows the rules of the Postgres adapter, with simpler maths. The lexical score counts
    the words of the query: a word in the title counts more than a word in the body. There is
    no stemming. The dense score is the dot product of the vectors. The hybrid score is RRF.
    """

    def __init__(self, documents: Sequence[SearchDocument] = ()) -> None:
        self.documents = list(documents)

    async def search(
        self,
        query: str,
        vector: Sequence[float] | None,
        *,
        mode: SearchMode,
        filters: SearchFilters,
        limit: int,
    ) -> list[SearchHit]:
        if mode is not SearchMode.LEXICAL and vector is None:
            raise ValueError(f"The {mode} mode needs the vector of the query")
        candidates = [d for d in self.documents if self._matches(d, filters)]
        lexical = self._rank({d.key: self._lexical(d, query) for d in candidates})
        dense = self._rank(
            {
                d.key: sum(a * b for a, b in zip(d.vector, vector or (), strict=True))
                for d in candidates
                if d.vector is not None and vector is not None
            }
        )
        if mode is SearchMode.LEXICAL:
            scores = {key: score for key, (score, _) in lexical.items()}
        elif mode is SearchMode.DENSE:
            scores = {key: score for key, (score, _) in dense.items()}
        else:
            scores = {}
            for part in (lexical, dense):
                for key, (_, rank) in part.items():
                    scores[key] = scores.get(key, 0.0) + 1.0 / (60 + rank)
        by_key = {d.key: d for d in candidates}
        ordered = sorted(scores, key=lambda key: (-scores[key], key))[:limit]
        return [self._hit(by_key[key], scores[key]) for key in ordered]

    async def get(self, repository: str, number: int) -> SearchHit | None:
        for d in self.documents:
            if d.repository == repository and d.number == number:
                return self._hit(d, 0.0)
        return None

    async def get_by_id(self, kind: ItemKind, item_id: int) -> SearchHit | None:
        for d in self.documents:
            if d.key == (kind, item_id):
                return self._hit(d, 0.0)
        return None

    async def similar(
        self, kind: ItemKind, item_id: int, *, filters: SearchFilters, limit: int
    ) -> list[SearchHit]:
        source = next((d for d in self.documents if d.key == (kind, item_id)), None)
        if source is None:
            return []
        candidates = [
            d for d in self.documents if d.key != source.key and self._matches(d, filters)
        ]
        dense = self._rank(
            {
                d.key: sum(a * b for a, b in zip(d.vector, source.vector, strict=True))
                for d in candidates
                if d.vector is not None and source.vector is not None
            }
        )
        if source.vector is None:  # by words; the fake does not choose them
            words = set(f"{source.title} {source.body or ''}".lower().split())
            dense = self._rank(
                {
                    d.key: float(len(words & set(f"{d.title} {d.body or ''}".lower().split())))
                    for d in candidates
                }
            )
        by_key = {d.key: d for d in candidates}
        ordered = sorted(dense, key=lambda key: dense[key][1])[:limit]
        return [self._hit(by_key[key], dense[key][0]) for key in ordered]

    @staticmethod
    def _hit(document: SearchDocument, score: float) -> SearchHit:
        return SearchHit(
            id=document.id,
            kind=document.kind,
            number=document.number,
            title=document.title,
            state=document.state,
            repository=document.repository,
            score=score,
            snippet=(document.body or document.title)[:200],
            body=document.body or "",
        )

    @staticmethod
    def _matches(document: SearchDocument, filters: SearchFilters) -> bool:
        return (
            (filters.repository is None or document.repository == filters.repository)
            and (filters.state is None or document.state == filters.state)
            and (filters.kind is None or document.kind == filters.kind)
            and set(filters.labels) <= set(document.labels)
        )

    @staticmethod
    def _lexical(document: SearchDocument, query: str) -> float:
        title = document.title.lower().split()
        body = (document.body or "").lower().split()
        return sum(2.0 * (word in title) + 1.0 * (word in body) for word in query.lower().split())

    @staticmethod
    def _rank(
        scores: dict[tuple[ItemKind, int], float],
    ) -> dict[tuple[ItemKind, int], tuple[float, int]]:
        """Keep the positive scores, and give each one its rank (1 is the best)."""
        positive = sorted(((s, k) for k, s in scores.items() if s > 0), key=lambda x: (-x[0], x[1]))
        return {key: (score, rank) for rank, (score, key) in enumerate(positive, start=1)}


class InMemoryItemLinks:
    """`ItemLinks` over the documents of an `InMemorySearchBackend`.

    `links` are (`owner/name`, number, type, target `owner/name`, target number).
    """

    def __init__(
        self,
        backend: InMemorySearchBackend,
        links: Sequence[tuple[str, int, str, str, int]] = (),
    ) -> None:
        self._backend = backend
        self.links = list(links)

    async def linked(self, kind: ItemKind, item_id: int) -> list[SearchHit]:
        documents = self._backend.documents
        source = next((d for d in documents if d.key == (kind, item_id)), None)
        if source is None:
            return []
        items = {(d.repository.lower(), d.number): d for d in documents}
        here = (source.repository.lower(), source.number)
        found: list[tuple[LinkType, SearchDocument]] = []
        for repository, number, type_, target_repository, target_number in self.links:
            start = (repository.lower(), number)
            end = (target_repository.lower(), target_number)
            for this, other, forward in ((start, end, True), (end, start, False)):
                item = items.get(other)
                if this != here or item is None:
                    continue
                if type_ != "closes":
                    found.append((LinkType(type_), item))
                    continue
                pull_request, issue = (source, item) if forward else (item, source)
                if pull_request.kind == ItemKind.PULL_REQUEST and issue.kind == ItemKind.ISSUE:
                    link = LinkType.CLOSES if forward else LinkType.CLOSED_BY
                    found.append((link, item))
        found.sort(key=lambda x: (x[0] == LinkType.RELATES_TO, x[1].repository, x[1].number))
        return [replace(self._backend._hit(d, 0.0), link=link) for link, d in found]


class InMemoryRelatedItemsStore:
    """A `RelatedItemsStore` in a dict. `indexed`: the items that have a search row."""

    def __init__(self, indexed: set[tuple[ItemKind, int]] | None = None) -> None:
        self.indexed = indexed
        self.lists: dict[tuple[ItemKind, int], tuple[str, datetime, list[SearchHit]]] = {}
        self.current: dict[tuple[ItemKind, int], str] = {}
        """The hash of the current text of each item, for `pending`."""
        self.created: dict[tuple[ItemKind, int], tuple[str, datetime]] = {}
        """The repository and the creation time of each item, for the selection of `pending`."""

    async def get(self, kind: ItemKind, item_id: int) -> StoredRelated | None:
        if (kind, item_id) not in self.lists:
            return None
        content_hash, computed_at, hits = self.lists[kind, item_id]
        return StoredRelated(content_hash, computed_at, list(hits))

    async def save(
        self, kind: ItemKind, item_id: int, content_hash: str, hits: Sequence[SearchHit]
    ) -> None:
        if self.indexed is not None and (kind, item_id) not in self.indexed:
            raise LookupError(f"The {kind} {item_id} is not indexed")
        self.lists[kind, item_id] = (content_hash, datetime.now(UTC), list(hits))

    async def pending(
        self, limit: int, selection: PendingSelection | None = None
    ) -> list[tuple[ItemKind, int]]:
        selection = selection or PendingSelection()
        if selection.repository is not None and selection.repository not in {
            repository for repository, _ in self.created.values()
        }:
            raise LookupError(f"The repository {selection.repository} is not known")
        keys = [
            key
            for key, current in sorted(self.current.items())
            if selection.force or key not in self.lists or self.lists[key][0] != current
        ]
        if selection.repository is not None:
            keys = [
                k for k in keys if k in self.created and self.created[k][0] == selection.repository
            ]
        if selection.items:
            keys = [k for k in keys if k in selection.items]
        if selection.after is not None:
            keys = [k for k in keys if k in self.created and self.created[k][1] > selection.after]
        if selection.before is not None:
            keys = [k for k in keys if k in self.created and self.created[k][1] < selection.before]
        keys.sort(
            key=lambda k: (
                (self.created[k][1], k)
                if k in self.created
                else (datetime.min.replace(tzinfo=UTC), k)
            )
        )
        if selection.first is not None:
            keys = keys[: min(limit, selection.first)]
        elif selection.last is not None:
            keys = keys[-min(limit, selection.last) :]
        else:
            keys = keys[:limit] if selection.direction == "forward" else keys[::-1][:limit]
        return (
            keys[::-1]
            if selection.direction == "backward" and (selection.first or selection.last)
            else keys
        )

    async def clear(self) -> None:
        self.lists.clear()
