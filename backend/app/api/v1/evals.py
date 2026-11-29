from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select

from app.api.v1.insights import available_models
from app.auth.dependencies import CurrentUser, get_current_user
from app.core.config import settings
from app.core.rate_limit import check_rate_limit
from app.db.models import AuditEvent, Document, EvalQuestion, EvalResult, EvalRun
from app.db.session import SessionLocal
from app.evals import service
from app.privacy.project import sanitize_project_text
from app.evals import retrieval
from app.projects.service import require_project_access

router = APIRouter(prefix="/projects", tags=["evals"])


class QuestionIn(BaseModel):
    question: str = Field(min_length=3, max_length=2000)
    expected_keywords: list[str] = Field(default_factory=list, max_length=10)
    expected_document_id: str | None = Field(default=None, max_length=36)


class QuestionOut(BaseModel):
    id: str
    question: str
    expected_keywords: list[str]
    expected_document_id: str | None
    # manual, or auto:rated / auto:postmortem (saved from a confirmed debug answer)
    origin: str = "manual"
    created_at: datetime


class RunIn(BaseModel):
    model: str | None = Field(default=None, max_length=100)


class RunOut(BaseModel):
    id: str
    model: str
    prompt_version: str
    status: str
    total: int
    completed: int
    passed: int
    avg_score: float | None
    avg_latency_ms: int | None
    total_tokens: int
    created_at: datetime
    finished_at: datetime | None


class ResultOut(BaseModel):
    id: str
    question: str
    answer: str
    citations: list[dict]
    checks: dict
    score: float
    passed: bool
    latency_ms: int
    tokens: int


class RunDetail(RunOut):
    results: list[ResultOut]


def _run_out(r: EvalRun) -> RunOut:
    return RunOut(**{f: getattr(r, f) for f in RunOut.model_fields})


@router.get("/{project_id}/eval/questions", response_model=list[QuestionOut])
async def list_questions(project_id: str, user: CurrentUser = Depends(get_current_user)) -> list[QuestionOut]:
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        rows = await session.scalars(
            select(EvalQuestion).where(EvalQuestion.project_id == project_id).order_by(EvalQuestion.created_at)
        )
        return [QuestionOut(**{f: getattr(q, f) for f in QuestionOut.model_fields}) for q in rows]


@router.post("/{project_id}/eval/questions", response_model=QuestionOut, status_code=201)
async def add_question(
    project_id: str, body: QuestionIn, user: CurrentUser = Depends(get_current_user)
) -> QuestionOut:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    keywords = [k.strip() for k in body.expected_keywords if k.strip()][:10]
    async with SessionLocal() as session:
        if body.expected_document_id and await session.scalar(
            select(Document.id).where(Document.id == body.expected_document_id, Document.project_id == project_id)
        ) is None:
            raise HTTPException(status_code=422, detail="Expected document isn't in this project")
        question = EvalQuestion(
            project_id=project_id,
            # Stored and re-sent to the model on every run, so it's sanitized like any question.
            question=await sanitize_project_text(project_id, body.question.strip()),
            expected_keywords=[await sanitize_project_text(project_id, k) for k in keywords],
            expected_document_id=body.expected_document_id,
            created_by=user.id,
        )
        session.add(question)
        await session.commit()
        await session.refresh(question)
        return QuestionOut(**{f: getattr(question, f) for f in QuestionOut.model_fields})


@router.delete("/{project_id}/eval/questions/{question_id}", status_code=204)
async def delete_question(project_id: str, question_id: str, user: CurrentUser = Depends(get_current_user)) -> Response:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    async with SessionLocal() as session:
        result = await session.execute(
            delete(EvalQuestion).where(EvalQuestion.id == question_id, EvalQuestion.project_id == project_id)
        )
        if result.rowcount == 0:
            raise HTTPException(status_code=404, detail="Question not found")
        await session.commit()
    return Response(status_code=204)


@router.get("/{project_id}/eval/runs", response_model=list[RunOut])
async def list_runs(project_id: str, user: CurrentUser = Depends(get_current_user)) -> list[RunOut]:
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        rows = await session.scalars(
            select(EvalRun).where(EvalRun.project_id == project_id).order_by(EvalRun.created_at.desc()).limit(50)
        )
        return [_run_out(r) for r in rows]


@router.post("/{project_id}/eval/runs", response_model=RunOut, status_code=201)
async def start_run(project_id: str, body: RunIn, user: CurrentUser = Depends(get_current_user)) -> RunOut:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    await check_rate_limit(f"eval:{user.id}", limit=5)
    model = body.model or settings.OLLAMA_MODEL
    installed = await available_models()
    if installed and model not in installed:
        raise HTTPException(status_code=422, detail=f"Model {model} isn't installed in Ollama")
    # One run at a time per project: runs compete for the same local model.
    async with SessionLocal() as session:
        if await session.scalar(select(EvalRun.id).where(EvalRun.project_id == project_id, EvalRun.status == "running")):
            raise HTTPException(status_code=409, detail="An evaluation is already running for this project")
        total = await session.scalar(
            select(func.count()).select_from(EvalQuestion).where(EvalQuestion.project_id == project_id)
        )
        if not total:
            raise HTTPException(status_code=422, detail="Add at least one test question first")
        run = EvalRun(
            project_id=project_id, model=model, prompt_version=service.prompt_version(), status="running",
            total=total, started_by=user.id,
        )
        session.add(run)
        session.add(AuditEvent(
            project_id=project_id, user_id=user.id, action="eval_started", details={"model": model},
        ))
        await session.commit()
        await session.refresh(run)
    await service.start(run.id, project_id)
    return _run_out(run)


@router.get("/{project_id}/eval/runs/{run_id}", response_model=RunDetail)
async def get_run(project_id: str, run_id: str, user: CurrentUser = Depends(get_current_user)) -> RunDetail:
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        run = await session.scalar(select(EvalRun).where(EvalRun.id == run_id, EvalRun.project_id == project_id))
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        results = await session.scalars(
            select(EvalResult).where(EvalResult.run_id == run_id).order_by(EvalResult.created_at)
        )
        return RunDetail(
            **_run_out(run).model_dump(),
            results=[ResultOut(**{f: getattr(r, f) for f in ResultOut.model_fields}) for r in results],
        )


@router.get("/{project_id}/eval/retrieval")
async def retrieval_check(project_id: str, user: CurrentUser = Depends(get_current_user)) -> dict:
    """Where search ranks each question's expected document: recall@k and MRR, no model call."""
    await require_project_access(user_id=user.id, project_id=project_id)
    await check_rate_limit(f"eval-retrieval:{user.id}")
    return await retrieval.evaluate(project_id)
