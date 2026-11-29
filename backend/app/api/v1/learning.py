"""What DevLens has learned from how the project is used: recurring problems, deployed fixes
whose error came back, and what to connect or import for the questions it couldn't answer."""
from fastapi import APIRouter, Depends

from app.auth.dependencies import CurrentUser, get_current_user
from app.core.rate_limit import check_rate_limit
from app.learning import gaps, recurring, regressions
from app.projects.service import require_project_access

router = APIRouter(prefix="/projects", tags=["learning"])


@router.get("/{project_id}/learning")
async def learning(project_id: str, user: CurrentUser = Depends(get_current_user)) -> dict:
    await require_project_access(user_id=user.id, project_id=project_id)
    await check_rate_limit(f"learning:{user.id}", limit=30)
    return {
        "recurring": await recurring.find(project_id),
        "regressions": await regressions.for_project(project_id),
        "gap_suggestions": await gaps.suggest(project_id),
    }
