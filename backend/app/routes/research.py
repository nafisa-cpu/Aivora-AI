from fastapi import APIRouter, Depends, Query

from app.models.entities import User
from app.security.auth import get_current_user
from app.security.guards import enforce_rate_limit
from app.services.web_research import run_web_research

router = APIRouter(
    prefix="/research",
    tags=["Web Research"],
    dependencies=[Depends(enforce_rate_limit)],
)


@router.get("/search")
async def search_web(
    q: str = Query(..., min_length=2, max_length=300),
    _current_user: User = Depends(get_current_user),
):
    return await run_web_research(q, max_results=4)
