from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from app.auth.dependencies import CurrentUser, get_current_user
from app.db.models import AnswerFeedback, ChatMessage, Conversation, DebugRun
from app.db.session import SessionLocal
from app.learning import autotests
from app.privacy.project import sanitize_project_text
from app.projects.service import require_project_access

router = APIRouter(prefix="/projects", tags=["feedback"])

Reason = Literal["wrong", "not_grounded", "incomplete", "privacy", "other"]


class FeedbackRequest(BaseModel):
    target_type: Literal["chat_message", "debug_run"]
    target_id: str = Field(max_length=36)
    rating: Literal[-1, 0, 1]  # 0 clears it
    reason: Reason | None = None
    comment: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def reasons_only_for_thumbs_down(self):
        if self.rating != -1:
            self.reason = None
        return self


class FeedbackResponse(BaseModel):
    rating: int
    reason: str | None


async def _require_target(session, project_id: str, user_id: str, target_type: str, target_id: str) -> None:
    if target_type == "chat_message":
        # Chats are private, so only the person who asked can rate the answer.
        exists = await session.scalar(
            select(ChatMessage.id)
            .join(Conversation, Conversation.id == ChatMessage.conversation_id)
            .where(
                ChatMessage.id == target_id,
                ChatMessage.role == "assistant",
                Conversation.project_id == project_id,
                Conversation.user_id == user_id,
            )
        )
    else:
        exists = await session.scalar(
            select(DebugRun.id).where(DebugRun.id == target_id, DebugRun.project_id == project_id)
        )
    if exists is None:
        raise HTTPException(status_code=404, detail="Answer not found")


@router.put("/{project_id}/feedback", response_model=FeedbackResponse)
async def rate_answer(
    project_id: str, body: FeedbackRequest, user: CurrentUser = Depends(get_current_user)
) -> FeedbackResponse:
    await require_project_access(user_id=user.id, project_id=project_id)
    # Free text goes through the Privacy Gateway like everything else stored.
    comment = (
        await sanitize_project_text(project_id, body.comment.strip()) if body.comment and body.comment.strip() else None
    )
    async with SessionLocal() as session:
        await _require_target(session, project_id, user.id, body.target_type, body.target_id)
        key = (
            AnswerFeedback.user_id == user.id,
            AnswerFeedback.target_type == body.target_type,
            AnswerFeedback.target_id == body.target_id,
        )
        if body.rating == 0:
            await session.execute(delete(AnswerFeedback).where(*key))
        else:
            values = dict(rating=body.rating, reason=body.reason, comment=comment, updated_at=datetime.now(timezone.utc))
            await session.execute(
                insert(AnswerFeedback)
                .values(project_id=project_id, user_id=user.id, target_type=body.target_type,
                        target_id=body.target_id, **values)
                .on_conflict_do_update(index_elements=["user_id", "target_type", "target_id"], set_=values)
            )
        await session.commit()
    if body.rating == 1 and body.target_type == "debug_run":
        # Confirmed helpful: its question becomes a test question for the search check.
        await autotests.from_debug_run(project_id=project_id, run_id=body.target_id, user_id=user.id, origin="auto:rated")
    return FeedbackResponse(rating=body.rating, reason=body.reason)


async def my_ratings(session, user_id: str, target_type: str, target_ids: list[str]) -> dict[str, dict]:
    if not target_ids:
        return {}
    rows = await session.scalars(
        select(AnswerFeedback).where(
            AnswerFeedback.user_id == user_id,
            AnswerFeedback.target_type == target_type,
            AnswerFeedback.target_id.in_(target_ids),
        )
    )
    return {f.target_id: {"rating": f.rating, "reason": f.reason} for f in rows}
