"""`/find-related`: find the pull requests that are related to one pull request.

This module is an inbound adapter: it turns the HTTP request into a call of the use case
`FindRelatedPullRequests`. The composition root, `create_app`, picks the use case.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel

from indexer.domain.search import SearchFilters
from indexer.search import MAX_LIMIT, SearchResult, to_result
from indexer.services.find_related_pull_requests import FindRelatedPullRequests

router = APIRouter(tags=["find-related"])

DEFAULT_CANDIDATES = 20
"""The route reranks fewer candidates than the service does: 50 take 10 to 20 seconds."""


class FindRelatedResponse(BaseModel):
    results: list[SearchResult]


@router.get("/find-related/{owner}/{repository}/{number}")
async def find_related(
    request: Request,
    owner: str,
    repository: str,
    number: int,
    state: Literal["open", "closed"] | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 10,
    candidates: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_CANDIDATES,
    any_repository: bool = False,
    rerank: bool = True,
) -> FindRelatedResponse:
    """Give the pull requests that are most like `owner/repository#number`, the best first.

    The search uses the stored embedding and the words of the pull request. With `rerank` (the
    default), a reranker puts the best `candidates` in a better order: it takes a few seconds, and
    the results are sorted by `rerank_score`. Without it, they are in the order of `score`.

    Only the repository of the pull request is searched, unless `any_repository` is true. `state`
    keeps only the open or the closed pull requests. The answer is 404 when the pull request is
    not indexed.
    """
    service: FindRelatedPullRequests | None = request.app.state.find_related
    if service is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Find-related needs the database")
    hits = await service.find(
        f"{owner}/{repository}",
        number,
        filters=SearchFilters(state=state),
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
