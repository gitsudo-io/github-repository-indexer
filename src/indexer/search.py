"""`/search`: search the indexed issues and pull requests.

This module is an inbound adapter: it turns the HTTP request into a call of the use case
`SearchItems`. The composition root, `create_app`, picks the use case.
"""

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from indexer.domain.search import ItemKind, LinkType, SearchFilters, SearchHit, SearchMode
from indexer.services.search_items import SearchItems

logger = logging.getLogger("indexer.search")

router = APIRouter(tags=["search"])

MAX_LIMIT = 50
Repository = Annotated[str, Field(pattern=r"^[^/\s]+/[^/\s]+$", description="owner/name")]

# The text of the parameters. `POST /search` (the body) and `GET /search` (the query) share it.
QUERY_TEXT = (
    "The words or the question to search for, 1 to 1000 characters. With `lexical` the words must"
    " be in the title or the body. With `dense` and `hybrid` the meaning counts too."
)
MODE_TEXT = (
    "`lexical` matches the words (full-text search). `dense` matches the meaning (the embedding"
    " of the query). `hybrid` (the default) fuses the two lists with reciprocal rank fusion."
)
REPOSITORY_TEXT = "Search only this repository (`owner/name`). Default: all repositories."
STATE_TEXT = "Keep only the items in this state. Default: all states."
KIND_TEXT = "`all` (the default) searches issues and pull requests."
LABELS_TEXT = "Keep only the items that have all of these labels. At most 20."
LIMIT_TEXT = "How many results to return, from 1 to 50."
RERANK_TEXT = (
    "Order the best candidates (at least 10, or `limit` if that is more) with a reranker. It is"
    " slower (about 2 seconds) and the results are then sorted by `rerank_score`. `score` is"
    " always the score of the search."
)


Kind = Literal["all", "pull_request", "issue"]


def to_kind(kind: Kind) -> ItemKind | None:
    """The `kind` of the filters: None for `all`."""
    return None if kind == "all" else ItemKind(kind)


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=1000, description=QUERY_TEXT)
    mode: SearchMode = Field(default=SearchMode.HYBRID, description=MODE_TEXT)
    repository: Repository | None = Field(default=None, description=REPOSITORY_TEXT)
    state: Literal["open", "closed"] | None = Field(default=None, description=STATE_TEXT)
    kind: Kind = Field(default="all", description=KIND_TEXT)
    labels: list[str] = Field(default_factory=list, max_length=20, description=LABELS_TEXT)
    limit: int = Field(default=10, ge=1, le=MAX_LIMIT, description=LIMIT_TEXT)
    rerank: bool = Field(default=False, description=RERANK_TEXT)


class SearchResult(BaseModel):
    id: int
    kind: ItemKind
    number: int
    title: str
    url: str
    state: str
    repository: str
    score: float
    rerank_score: float | None
    snippet: str
    link: LinkType | None = None
    """A recorded link to the source (`/find-related` only)."""


class SearchResponse(BaseModel):
    results: list[SearchResult]


def to_result(hit: SearchHit) -> SearchResult:
    return SearchResult(
        id=hit.id,
        kind=hit.kind,
        number=hit.number,
        title=hit.title,
        url=hit.url,
        state=hit.state,
        repository=hit.repository,
        score=hit.score,
        rerank_score=hit.rerank_score,
        snippet=hit.snippet,
        link=hit.link,
    )


async def run_search(request: Request, body: SearchRequest) -> SearchResponse:
    search: SearchItems | None = request.app.state.search
    if search is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Search needs the database")
    filters = SearchFilters(
        repository=body.repository,
        state=body.state,
        labels=tuple(dict.fromkeys(body.labels)),
        kind=to_kind(body.kind),
    )
    hits = await search.search(
        body.query, mode=body.mode, filters=filters, limit=body.limit, rerank=body.rerank
    )
    return SearchResponse(results=[to_result(hit) for hit in hits])


@router.post("/search")
async def search_post(request: Request, body: SearchRequest) -> SearchResponse:
    """Search the issues and pull requests.

    Filters: `kind` (`all` by default, `pull_request` or `issue`), `repository` (`owner/name`),
    `state`, and `labels` (an item must have all of them). `mode` is `hybrid` (the default),
    `lexical` or `dense`.

    `rerank` (the default is false) puts the best candidates in a better order with a reranker.
    It is slower (about 2 seconds). The results are then sorted by `rerank_score`. `score` is
    always the score of the search.
    """
    return await run_search(request, body)


@router.get("/search")
async def search_get(
    request: Request,
    query: Annotated[str, Query(min_length=1, max_length=1000, description=QUERY_TEXT)],
    mode: Annotated[SearchMode, Query(description=MODE_TEXT)] = SearchMode.HYBRID,
    repository: Annotated[Repository | None, Query(description=REPOSITORY_TEXT)] = None,
    state: Annotated[Literal["open", "closed"] | None, Query(description=STATE_TEXT)] = None,
    label: Annotated[
        list[str] | None,
        Query(
            max_length=20,
            description=LABELS_TEXT + " Repeat `label` to ask for more than one.",
        ),
    ] = None,
    kind: Annotated[Kind, Query(description=KIND_TEXT)] = "all",
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT, description=LIMIT_TEXT)] = 10,
    rerank: Annotated[bool, Query(description=RERANK_TEXT)] = False,
) -> SearchResponse:
    """The same as `POST /search`, for `curl`. Repeat `label` to ask for more than one."""
    body = SearchRequest(
        query=query,
        mode=mode,
        repository=repository,
        state=state,
        kind=kind,
        labels=label or [],
        limit=limit,
        rerank=rerank,
    )
    return await run_search(request, body)
