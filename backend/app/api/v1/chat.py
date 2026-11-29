import asyncio
import json
import logging
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, update

from app.ai.usage import usage_scope
from app.api.v1.feedback import my_ratings
from app.auth.dependencies import CurrentUser, get_current_user
from app.chat.service import AnswerStream, build_messages, extract_citations, gather_sources
from app.core.config import settings
from app.core.rate_limit import check_rate_limit
from app.db.models import AuditEvent, ChatMessage, Conversation, Document, Project
from app.db.session import SessionLocal
from app.privacy.project import sanitize_project
from app.projects.service import require_project_access

logger = logging.getLogger("devlens")

router = APIRouter(prefix="/projects", tags=["chat"])

NEW_CHAT_TITLE = "New chat"
TITLE_CHARS = 80


class ConversationResponse(BaseModel):
    id: str
    title: str
    created_at: datetime
    updated_at: datetime


class MessageResponse(BaseModel):
    id: str
    role: str
    content: str
    citations: list[dict]
    suggestions: list[str]
    feedback: dict | None = None
    created_at: datetime


class ConversationDetail(ConversationResponse):
    messages: list[MessageResponse]


class MessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=4000)


def _conversation_response(c: Conversation) -> ConversationResponse:
    return ConversationResponse(id=c.id, title=c.title, created_at=c.created_at, updated_at=c.updated_at)


async def _get_conversation(session, *, project_id: str, conversation_id: str, user_id: str) -> Conversation:
    # Conversations are private: only the person who started one can see it.
    conversation = await session.scalar(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.project_id == project_id,
            Conversation.user_id == user_id,
        )
    )
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conversation


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


@router.get("/{project_id}/conversations", response_model=list[ConversationResponse])
async def list_conversations(
    project_id: str, user: CurrentUser = Depends(get_current_user)
) -> list[ConversationResponse]:
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        rows = await session.scalars(
            select(Conversation)
            .where(Conversation.project_id == project_id, Conversation.user_id == user.id)
            .order_by(Conversation.updated_at.desc())
        )
        return [_conversation_response(c) for c in rows]


@router.post("/{project_id}/conversations", response_model=ConversationResponse, status_code=201)
async def create_conversation(project_id: str, user: CurrentUser = Depends(get_current_user)) -> ConversationResponse:
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        conversation = Conversation(project_id=project_id, user_id=user.id, title=NEW_CHAT_TITLE)
        session.add(conversation)
        await session.commit()
        await session.refresh(conversation)
        return _conversation_response(conversation)


@router.get("/{project_id}/conversations/{conversation_id}", response_model=ConversationDetail)
async def get_conversation(
    project_id: str, conversation_id: str, user: CurrentUser = Depends(get_current_user)
) -> ConversationDetail:
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        conversation = await _get_conversation(
            session, project_id=project_id, conversation_id=conversation_id, user_id=user.id
        )
        messages = list(await session.scalars(
            select(ChatMessage).where(ChatMessage.conversation_id == conversation_id).order_by(ChatMessage.created_at)
        ))
        ratings = await my_ratings(session, user.id, "chat_message", [m.id for m in messages if m.role == "assistant"])
        return ConversationDetail(
            **_conversation_response(conversation).model_dump(),
            messages=[
                MessageResponse(
                    id=m.id, role=m.role, content=m.content, citations=m.citations,
                    suggestions=m.suggestions, feedback=ratings.get(m.id), created_at=m.created_at,
                )
                for m in messages
            ],
        )


@router.delete("/{project_id}/conversations/{conversation_id}", status_code=204)
async def delete_conversation(
    project_id: str, conversation_id: str, user: CurrentUser = Depends(get_current_user)
) -> Response:
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        conversation = await _get_conversation(
            session, project_id=project_id, conversation_id=conversation_id, user_id=user.id
        )
        await session.delete(conversation)  # messages cascade
        await session.commit()
    return Response(status_code=204)


async def _answer_events(
    *,
    project_id: str,
    conversation_id: str,
    user_id: str,
    raw_question: str | None,
    history: list[tuple[str, str]],
    question: str | None = None,
):
    """Server-sent events for one answer.

    Events: status {step, state, detail} as each step starts and finishes, user_message
    (the stored, redacted question), token {text}, then done {id, citations, suggestions,
    elapsed_ms} or error {detail}. Pass raw_question for a new message, or question
    (already stored) to regenerate.
    """
    started = time.monotonic()

    def status(step: str, state: str, detail: str | None = None) -> str:
        return _sse("status", {"step": step, "state": state, "detail": detail})

    with usage_scope(project_id=project_id, user_id=user_id, feature="chat", ref_id=conversation_id):
        try:
            if raw_question is not None:
                yield status("privacy", "active")
                result = await sanitize_project(project_id, raw_question)
                question = result.text
                n = len(result.findings)
                yield status("privacy", "done", f"{n} item{'s' if n != 1 else ''} redacted" if n else "Nothing to redact")

                async with SessionLocal() as session:
                    conversation = await session.get(Conversation, conversation_id)
                    message = ChatMessage(conversation_id=conversation_id, role="user", content=question, citations=[])
                    session.add(message)
                    if conversation.title == NEW_CHAT_TITLE:
                        conversation.title = question[:TITLE_CHARS]
                    conversation.updated_at = datetime.now(timezone.utc)
                    session.add(AuditEvent(
                        project_id=project_id, user_id=user_id, action="chat_message",
                        details={"conversation_id": conversation_id},
                    ))
                    await session.commit()
                    yield _sse("user_message", {"id": message.id, "content": question, "redactions": n})

            async with SessionLocal() as session:
                project_name = await session.scalar(select(Project.name).where(Project.id == project_id))
                titles = dict((await session.execute(
                    select(Document.id, Document.title)
                    .where(Document.project_id == project_id)
                    .order_by(Document.created_at.desc())
                )).all())

            answer, citations, suggestions = "", [], []
            if not titles:
                answer = "This project has no imported knowledge yet. Import chats, logs or documents first."
                yield _sse("token", {"text": answer})
            else:
                yield status("search", "active")
                sources = await gather_sources(project_id, question, history)
                docs = len({s["document_id"] for s in sources})
                yield status("search", "done", f"{len(sources)} passages from {docs} document{'s' if docs != 1 else ''}")

                messages = build_messages(
                    project_name=project_name,
                    document_titles=list(titles.values()),
                    sources=sources,
                    history=history,
                    question=question,
                )
                stream = AnswerStream(messages)
                yield status("read", "active")
                writing = False
                async with asyncio.timeout(settings.MODEL_TIMEOUT_SECONDS + settings.MODEL_QUEUE_TIMEOUT_SECONDS):
                    async for piece in stream:
                        if not writing:
                            writing = True
                            yield status("read", "done")
                            yield status("write", "active")
                        answer += piece
                        yield _sse("token", {"text": piece})
                if not writing:
                    yield status("read", "done")
                yield status("write", "done")

                yield status("cite", "active")
                answer = answer.strip()
                citations = extract_citations(answer, sources, titles)
                suggestions = stream.suggestions
                yield status("cite", "done", f"{len(citations)} source{'s' if len(citations) != 1 else ''} cited")

            async with SessionLocal() as session:
                reply = ChatMessage(
                    conversation_id=conversation_id, role="assistant", content=answer,
                    citations=citations, suggestions=suggestions,
                )
                session.add(reply)
                await session.execute(
                    update(Conversation)
                    .where(Conversation.id == conversation_id)
                    .values(updated_at=datetime.now(timezone.utc))
                )
                await session.commit()
                yield _sse("done", {
                    "id": reply.id,
                    "citations": citations,
                    "suggestions": suggestions,
                    "elapsed_ms": round((time.monotonic() - started) * 1000),
                })
        except Exception as exc:
            reason = "timeout" if isinstance(exc, TimeoutError) else type(exc).__name__
            logger.warning("Chat answer failed: %s", reason)
            yield _sse("error", {
                "detail": "The model took too long. Try again, or use a smaller model."
                if reason == "timeout" else "Something went wrong while answering. Try again.",
            })


def _stream(events) -> StreamingResponse:
    # no-transform/X-Accel-Buffering stop proxies from holding back the stream.
    return StreamingResponse(
        events,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


async def _history(session, conversation_id: str) -> list[ChatMessage]:
    return list(await session.scalars(
        select(ChatMessage).where(ChatMessage.conversation_id == conversation_id).order_by(ChatMessage.created_at)
    ))


@router.post("/{project_id}/conversations/{conversation_id}/messages")
async def send_message(
    project_id: str,
    conversation_id: str,
    body: MessageCreate,
    user: CurrentUser = Depends(get_current_user),
) -> StreamingResponse:
    """Stream an answer as server-sent events (see _answer_events)."""
    await check_rate_limit(f"chat:{user.id}")
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        await _get_conversation(session, project_id=project_id, conversation_id=conversation_id, user_id=user.id)
        history = [(m.role, m.content) for m in await _history(session, conversation_id)]
    return _stream(_answer_events(
        project_id=project_id, conversation_id=conversation_id, user_id=user.id,
        raw_question=body.content, history=history,
    ))


@router.post("/{project_id}/conversations/{conversation_id}/regenerate")
async def regenerate(
    project_id: str,
    conversation_id: str,
    user: CurrentUser = Depends(get_current_user),
) -> StreamingResponse:
    """Replace the last answer with a new one to the same question."""
    await check_rate_limit(f"chat:{user.id}")
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        await _get_conversation(session, project_id=project_id, conversation_id=conversation_id, user_id=user.id)
        messages = await _history(session, conversation_id)
        if messages and messages[-1].role == "assistant":
            await session.delete(messages.pop())
            await session.commit()
        if not messages or messages[-1].role != "user":
            raise HTTPException(status_code=409, detail="Nothing to regenerate")
        question = messages[-1].content
        history = [(m.role, m.content) for m in messages[:-1]]
    return _stream(_answer_events(
        project_id=project_id, conversation_id=conversation_id, user_id=user.id,
        raw_question=None, question=question, history=history,
    ))
