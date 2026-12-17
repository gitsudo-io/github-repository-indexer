"""`/find-related`: find the issues and pull requests that are related to one of them.

This module is an inbound adapter: it turns the HTTP request into a call of the use case
`FindRelatedItems`. The composition root, `create_app`, picks the use case.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel

from indexer.domain.search import SearchFilters
from indexer.search import MAX_LIMIT, Kind, SearchResult, to_kind, to_result
from indexer.services.find_related_items import (
    CACHED_CANDIDATES,
    CACHED_LIMIT,
    FindRelatedItems,
)

router = APIRouter(tags=["find-related"])

DEFAULT_CANDIDATES = CACHED_CANDIDATES
"""The route reranks fewer candidates than the service does: 50 take 10 to 20 seconds."""


class FindRelatedResponse(BaseModel):
    results: list[SearchResult]
    cached: bool = False
    """True when the list was computed before by a job (the default request only)."""


@router.get("/find-related/{owner}/{repository}/{number}")
async def find_related(
    request: Request,
    owner: str,
    repository: str,
    number: int,
    state: Annotated[
        Literal["open", "closed"] | None,
        Query(description="Keep only the items in this state. Default: all states."),
    ] = None,
    kind: Annotated[
        Kind,
        Query(description="`all` (the default) gives issues and pull requests."),
    ] = "all",
    limit: Annotated[
        int,
        Query(
            ge=1,
            le=MAX_LIMIT,
            description=(
                "How many results to return: the first `limit` after the candidates are"
                " ordered. It does not change the cost, because the reranker has already scored"
                " all the candidates. It cannot give more results than `candidates`."
            ),
        ),
    ] = 10,
    candidates: Annotated[
        int,
        Query(
            ge=1,
            le=MAX_LIMIT,
            description=(
                "How many items the search takes before the reranker orders them. A"
                " bigger number lets a good match that the search ranked low reach the top, but"
                " the reranker takes more time (about 4 s for 20, 10 to 20 s for 50)."
            ),
        ),
    ] = DEFAULT_CANDIDATES,
    any_repository: Annotated[
        bool,
        Query(description=("Search all repositories. Default: only the repository of the source.")),
    ] = False,
    rerank: Annotated[
        bool,
        Query(
            description=(
                "Order the candidates with the reranker (slower, better). Without it, the order"
                " is the order of `score`."
            )
        ),
    ] = True,
) -> FindRelatedResponse:
    """Give the items that are most like the issue or pull request `owner/repository#number`.

    The number is an issue or a pull request. `kind` limits the results to one kind.

    The default request (the repository of the source, `kind=all`, no `state`, `rerank`, the default
    `candidates`, and `limit` of 10 or less) is answered from the list that a job computed (when
    the item changed, or when a related item changed), if there is one that is current: `cached` is
    then true. Any other request is computed now.

    Recorded links come first, whatever their similarity, and have `link`: `closes`, `closed_by`
    or `relates_to`.

    The search compares the stored embedding of the source with those of the others. With
    `rerank` (the default), a reranker puts the best `candidates` in a better order: it takes a
    few seconds, and the results are sorted by `rerank_score`. Without it, they are in the order
    of `score`.

    Only the repository of the source is searched, unless `any_repository` is true. `state`
    keeps only the open or the closed items. The answer is 404 when the number is not indexed.
    """
    service: FindRelatedItems | None = request.app.state.find_related
    if service is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Find-related needs the database")
    default_request = (
        not any_repository
        and state is None
        and kind == "all"
        and rerank
        and candidates == DEFAULT_CANDIDATES
        and limit <= CACHED_LIMIT
    )
    if default_request:
        stored = await service.cached(f"{owner}/{repository}", number, limit=limit)
        if stored is not None:
            return FindRelatedResponse(results=[to_result(hit) for hit in stored], cached=True)
    hits = await service.find(
        f"{owner}/{repository}",
        number,
        filters=SearchFilters(state=state, kind=to_kind(kind)),
        any_repository=any_repository,
        limit=limit,
        candidates=candidates,
        rerank=rerank,
    )
    if hits is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"{owner}/{repository}#{number} is not indexed"
        )
    return FindRelatedResponse(results=[to_result(hit) for hit in hits])
