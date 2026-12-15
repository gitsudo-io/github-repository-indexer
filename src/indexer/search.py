"""`/search`: search the indexed pull requests.

This module is an inbound adapter: it turns the HTTP request into a call of the use case
`SearchPullRequests`. The composition root, `create_app`, picks the use case.
"""

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from indexer.domain.search import SearchFilters, SearchHit, SearchMode
from indexer.services.search_pull_requests import SearchPullRequests

logger = logging.getLogger("indexer.search")

router = APIRouter(tags=["search"])

MAX_LIMIT = 50
Repository = Annotated[str, Field(pattern=r"^[^/\s]+/[^/\s]+$", description="owner/name")]


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=1000)
    mode: SearchMode = SearchMode.HYBRID
    repository: Repository | None = None
    state: Literal["open", "closed"] | None = None
    labels: list[str] = Field(default_factory=list, max_length=20)
    limit: int = Field(default=10, ge=1, le=MAX_LIMIT)
    rerank: bool = False


class SearchResult(BaseModel):
    id: int
    number: int
    title: str
    url: str
    state: str
    repository: str
    score: float
    rerank_score: float | None
    snippet: str


class SearchResponse(BaseModel):
    results: list[SearchResult]


def to_result(hit: SearchHit) -> SearchResult:
    return SearchResult(
        id=hit.pull_request_id,
        number=hit.number,
        title=hit.title,
        url=hit.url,
        state=hit.state,
        repository=hit.repository,
        score=hit.score,
        rerank_score=hit.rerank_score,
        snippet=hit.snippet,
    )


async def run_search(request: Request, body: SearchRequest) -> SearchResponse:
    search: SearchPullRequests | None = request.app.state.search
    if search is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Search needs the database")
    filters = SearchFilters(
        repository=body.repository, state=body.state, labels=tuple(dict.fromkeys(body.labels))
    )
    hits = await search.search(
        body.query, mode=body.mode, filters=filters, limit=body.limit, rerank=body.rerank
    )
    return SearchResponse(results=[to_result(hit) for hit in hits])


@router.post("/search")
async def search_post(request: Request, body: SearchRequest) -> SearchResponse:
    """Search the pull requests.

    Filters: `repository` (`owner/name`), `state`, and `labels` (a pull request must have all of
    them). `mode` is `hybrid` (the default), `lexical` or `dense`.

    `rerank` (the default is false) puts the best candidates in a better order with a reranker.
    It is slower (about 2 seconds). The results are then sorted by `rerank_score`. `score` is
    always the score of the search.
    """
    return await run_search(request, body)


@router.get("/search")
async def search_get(
    request: Request,
    query: Annotated[str, Query(min_length=1, max_length=1000)],
    mode: SearchMode = SearchMode.HYBRID,
    repository: Annotated[Repository | None, Query()] = None,
    state: Literal["open", "closed"] | None = None,
    label: Annotated[list[str] | None, Query(max_length=20)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 10,
    rerank: bool = False,
) -> SearchResponse:
    """The same as `POST /search`, for `curl`. Repeat `label` to ask for more than one."""
    body = SearchRequest(
        query=query,
        mode=mode,
        repository=repository,
        state=state,
        labels=label or [],
        limit=limit,
        rerank=rerank,
    )
    return await run_search(request, body)
