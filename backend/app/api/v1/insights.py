"""Usage, cost and quality insights across the projects a user belongs to.

Visibility: every member sees project-level totals. Per-person breakdowns show names only
for projects the requester administers; elsewhere other people collapse into "Other members".
Cost uses each project's current price list, so changing a price re-costs history ("at
current prices"), which is also how admins model a switch to a paid model.
"""
import csv
import io
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import and_, case, func, literal, or_, select, text
from sqlalchemy.dialects.postgresql import insert

from app.ai.usage import model_key
from app.auth.dependencies import CurrentUser, get_current_user
from app.core.config import settings
from app.db.models import (
    AnswerFeedback,
    ChatMessage,
    Conversation,
    DebugRun,
    ModelPrice,
    ModelUsage,
    Project,
    ProjectMember,
    User,
)
from app.db.session import SessionLocal
from app.projects.service import require_project_access

router = APIRouter(tags=["insights"])

OTHERS = "__others__"

# Legacy zone names some browsers still report (ICU keeps them) that Postgres no longer knows.
TZ_ALIASES = {
    "Asia/Calcutta": "Asia/Kolkata",
    "Asia/Saigon": "Asia/Ho_Chi_Minh",
    "Asia/Katmandu": "Asia/Kathmandu",
    "Asia/Rangoon": "Asia/Yangon",
    "Asia/Dacca": "Asia/Dhaka",
    "Asia/Thimbu": "Asia/Thimphu",
    "Asia/Ulan_Bator": "Asia/Ulaanbaatar",
    "Europe/Kiev": "Europe/Kyiv",
    "Atlantic/Faeroe": "Atlantic/Faroe",
    "America/Buenos_Aires": "America/Argentina/Buenos_Aires",
    "America/Godthab": "America/Nuuk",
    "Pacific/Truk": "Pacific/Chuuk",
    "Pacific/Ponape": "Pacific/Pohnpei",
}
_pg_zones: set[str] | None = None


async def resolve_tz(tz: str) -> str:
    """A zone name both Python and Postgres accept, or 422."""
    global _pg_zones
    if _pg_zones is None:
        async with SessionLocal() as session:
            _pg_zones = set((await session.scalars(text("SELECT name FROM pg_timezone_names"))).all())
    for name in (tz, TZ_ALIASES.get(tz)):
        if name and name in _pg_zones:
            try:
                ZoneInfo(name)
                return name
            except (ZoneInfoNotFoundError, ValueError):
                pass
    raise HTTPException(status_code=422, detail="Unknown time zone")
MAX_RANGE_DAYS = 366
EXCERPT_CHARS = 280


# ---------- shared filtering ----------


@dataclass
class Scope:
    user_id: str
    project_ids: list[str]
    admin_ids: set[str]
    names: dict[str, str]
    tz: str
    start: date
    end: date

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1


async def _scope(
    user: CurrentUser,
    project_ids: str | None,
    start: date | None,
    end: date | None,
    tz: str,
) -> Scope:
    tz = await resolve_tz(tz)
    today = datetime.now(ZoneInfo(tz)).date()
    end = end or today
    start = start or end - timedelta(days=29)
    if start > end or (end - start).days >= MAX_RANGE_DAYS:
        raise HTTPException(status_code=422, detail="Date range must be 1 to 366 days")

    async with SessionLocal() as session:
        rows = (await session.execute(
            select(ProjectMember.project_id, ProjectMember.role, Project.name)
            .join(Project, Project.id == ProjectMember.project_id)
            .where(ProjectMember.user_id == user.id)
        )).all()
    roles = {pid: role for pid, role, _ in rows}
    wanted = [p for p in (project_ids or "").split(",") if p] or list(roles)
    # Unknown or inaccessible ids are dropped silently, like any other filter that matches nothing.
    selected = [p for p in wanted if p in roles]
    return Scope(
        user_id=user.id,
        project_ids=selected,
        admin_ids={p for p in selected if roles[p] == "admin"},
        names={pid: name for pid, _, name in rows},
        tz=tz,
        start=start,
        end=end,
    )


def local_day(column, tz: str):
    return func.date(func.timezone(tz, column))


def _cost():
    price = (
        ModelUsage.prompt_tokens * func.coalesce(ModelPrice.input_per_1k, 0)
        + ModelUsage.completion_tokens * func.coalesce(ModelPrice.output_per_1k, 0)
    ) / 1000
    return func.coalesce(func.sum(price), 0)


def _usage_from(stmt):
    return stmt.select_from(ModelUsage).outerjoin(
        ModelPrice,
        and_(ModelPrice.project_id == ModelUsage.project_id, ModelPrice.model == ModelUsage.model),
    )


def _usage_filters(scope: Scope, start: date, end: date, feature: str | None, model: str | None, user_id: str | None):
    day = local_day(ModelUsage.created_at, scope.tz)
    filters = [
        ModelUsage.project_id.in_(scope.project_ids or [""]),
        day >= start,
        day <= end,
    ]
    if feature:
        filters.append(ModelUsage.feature == feature)
    if model:
        filters.append(ModelUsage.model == model)
    if user_id:
        # Filtering to another person is only meaningful where you may see their name.
        visible = or_(ModelUsage.project_id.in_(scope.admin_ids or [""]), literal(user_id == scope.user_id))
        filters += [ModelUsage.user_id == user_id, visible]
    return filters


def _usage_label(scope: Scope):
    """The user id where the requester may see it, else the shared "others" bucket."""
    return case(
        (
            or_(ModelUsage.project_id.in_(scope.admin_ids or [""]), ModelUsage.user_id == scope.user_id),
            func.coalesce(ModelUsage.user_id, literal(OTHERS)),
        ),
        else_=literal(OTHERS),
    )


async def _emails(session, ids: set[str]) -> dict[str, str]:
    ids = {i for i in ids if i and i != OTHERS}
    if not ids:
        return {}
    return dict((await session.execute(select(User.id, User.email).where(User.id.in_(ids)))).all())


def _label(user_id: str | None, me: str, emails: dict[str, str]) -> str:
    if user_id == OTHERS or user_id is None:
        return "Other members"
    if user_id == me:
        return f"{emails.get(user_id, 'You')} (you)"
    return emails.get(user_id, "Deleted user")


# ---------- usage ----------


async def _totals(session, scope: Scope, start: date, end: date, feature, model, user_id) -> dict:
    filters = _usage_filters(scope, start, end, feature, model, user_id)
    llm = ModelUsage.feature != "embedding"
    row = (await session.execute(_usage_from(select(
        func.count(),
        func.coalesce(func.sum(ModelUsage.prompt_tokens), 0),
        func.coalesce(func.sum(ModelUsage.completion_tokens), 0),
        _cost(),
        # Latency only for generation: embeddings are milliseconds and would mask it.
        func.avg(case((llm, ModelUsage.latency_ms))),
        func.percentile_cont(0.95).within_group(case((llm, ModelUsage.latency_ms))),
        func.count().filter(ModelUsage.status != "ok"),
    )).where(*filters))).one()
    requests, prompt, completion, cost, avg_latency, p95, failures = row
    return {
        "requests": requests,
        "prompt_tokens": int(prompt),
        "completion_tokens": int(completion),
        "tokens": int(prompt) + int(completion),
        "cost": float(cost),
        "avg_latency_ms": round(avg_latency) if avg_latency is not None else None,
        "p95_latency_ms": round(p95) if p95 is not None else None,
        "error_rate": failures / requests if requests else 0,
    }


async def _grouped(session, scope: Scope, key, filters) -> list[dict]:
    rows = (await session.execute(_usage_from(select(
        key.label("key"),
        func.count(),
        func.coalesce(func.sum(ModelUsage.prompt_tokens + ModelUsage.completion_tokens), 0),
        _cost(),
        func.avg(ModelUsage.latency_ms),
    )).where(*filters).group_by(key).order_by(func.sum(ModelUsage.prompt_tokens + ModelUsage.completion_tokens).desc()))).all()
    return [
        {"key": k, "requests": n, "tokens": int(t), "cost": float(c), "avg_latency_ms": round(lat or 0)}
        for k, n, t, c, lat in rows
    ]


@router.get("/insights/usage")
async def usage_insights(
    project_ids: str | None = None,
    start: date | None = None,
    end: date | None = None,
    tz: str = "UTC",
    feature: str | None = None,
    model: str | None = None,
    user_id: str | None = None,
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    scope = await _scope(user, project_ids, start, end, tz)
    filters = _usage_filters(scope, scope.start, scope.end, feature, model, user_id)
    prev_end = scope.start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=scope.days - 1)
    day = local_day(ModelUsage.created_at, scope.tz)

    async with SessionLocal() as session:
        totals = await _totals(session, scope, scope.start, scope.end, feature, model, user_id)
        previous = await _totals(session, scope, prev_start, prev_end, feature, model, user_id)
        daily_rows = (await session.execute(_usage_from(select(
            day, ModelUsage.feature, func.count(),
            func.coalesce(func.sum(ModelUsage.prompt_tokens + ModelUsage.completion_tokens), 0), _cost(),
        )).where(*filters).group_by(day, ModelUsage.feature).order_by(day))).all()
        by_feature = await _grouped(session, scope, ModelUsage.feature, filters)
        by_model = await _grouped(session, scope, ModelUsage.model, filters)
        by_project = await _grouped(session, scope, ModelUsage.project_id, filters)
        by_user = await _grouped(session, scope, _usage_label(scope), filters)

        # Filter options come from the whole range, unfiltered, so choosing one doesn't hide the rest.
        base = _usage_filters(scope, scope.start, scope.end, None, None, None)
        models = (await session.scalars(select(ModelUsage.model).where(*base).distinct().order_by(ModelUsage.model))).all()
        user_options = set((await session.scalars(
            select(ModelUsage.user_id).where(*base, ModelUsage.project_id.in_(scope.admin_ids or [""])).distinct()
        )).all()) | {scope.user_id}
        emails = await _emails(session, user_options | {u["key"] for u in by_user})
        budgets = await _budgets(session, scope)

    for u in by_user:
        u["label"] = _label(u["key"], scope.user_id, emails)
    for p in by_project:
        p["label"] = scope.names.get(p["key"], "Deleted project")

    return {
        "range": {"start": scope.start, "end": scope.end, "previous_start": prev_start, "previous_end": prev_end},
        "totals": totals,
        "previous": previous,
        "daily": [
            {"date": d, "feature": f, "requests": n, "tokens": int(t), "cost": float(c)}
            for d, f, n, t, c in daily_rows
        ],
        "by_feature": by_feature,
        "by_model": by_model,
        "by_project": by_project,
        "by_user": by_user,
        "budgets": budgets,
        "projects": [
            {"id": pid, "name": scope.names[pid], "admin": pid in scope.admin_ids} for pid in scope.project_ids
        ],
        "options": {
            "models": models,
            "features": ["chat", "debug_analysis", "claim_check", "embedding", "eval", "timeline", "digest"],
            "users": sorted(
                ({"id": u, "label": _label(u, scope.user_id, emails)} for u in user_options if u),
                key=lambda o: o["label"],
            ),
        },
    }


async def _budgets(session, scope: Scope) -> list[dict]:
    zone = ZoneInfo(scope.tz)
    month_start = datetime.now(zone).date().replace(day=1)
    day = local_day(ModelUsage.created_at, scope.tz)
    spent = {
        pid: (int(t), float(c))
        for pid, t, c in (await session.execute(_usage_from(select(
            ModelUsage.project_id,
            func.coalesce(func.sum(ModelUsage.prompt_tokens + ModelUsage.completion_tokens), 0),
            _cost(),
        )).where(ModelUsage.project_id.in_(scope.project_ids or [""]), day >= month_start)
            .group_by(ModelUsage.project_id))).all()
    }
    projects = (await session.scalars(select(Project).where(Project.id.in_(scope.project_ids or [""])))).all()
    return [
        {
            "project_id": p.id,
            "name": p.name,
            "admin": p.id in scope.admin_ids,
            "month_tokens": spent.get(p.id, (0, 0.0))[0],
            "month_cost": spent.get(p.id, (0, 0.0))[1],
            "budget_usd": float(p.monthly_budget_usd) if p.monthly_budget_usd is not None else None,
            "token_budget": p.monthly_token_budget,
        }
        for p in sorted(projects, key=lambda p: p.name.lower())
    ]


async def _request_rows(scope: Scope, filters, limit: int) -> list[dict]:
    async with SessionLocal() as session:
        rows = (await session.execute(_usage_from(select(
            ModelUsage.created_at, ModelUsage.project_id, _usage_label(scope), ModelUsage.feature, ModelUsage.model,
            ModelUsage.prompt_tokens, ModelUsage.completion_tokens, ModelUsage.latency_ms, ModelUsage.status,
            ModelUsage.estimated,
            ((ModelUsage.prompt_tokens * func.coalesce(ModelPrice.input_per_1k, 0)
              + ModelUsage.completion_tokens * func.coalesce(ModelPrice.output_per_1k, 0)) / 1000),
        )).where(*filters).order_by(ModelUsage.created_at.desc()).limit(limit))).all()
        emails = await _emails(session, {r[2] for r in rows})
    return [
        {
            "time": r[0], "project": scope.names.get(r[1], "Deleted project"),
            "user": _label(r[2], scope.user_id, emails), "feature": r[3], "model": r[4],
            "prompt_tokens": r[5], "completion_tokens": r[6], "latency_ms": r[7], "status": r[8],
            "estimated": r[9], "cost": float(r[10] or 0),
        }
        for r in rows
    ]


@router.get("/insights/usage/requests")
async def usage_requests(
    project_ids: str | None = None,
    start: date | None = None,
    end: date | None = None,
    tz: str = "UTC",
    feature: str | None = None,
    model: str | None = None,
    user_id: str | None = None,
    day: date | None = None,
    limit: int = Query(default=100, le=500),
    user: CurrentUser = Depends(get_current_user),
) -> list[dict]:
    """The individual calls behind a chart: the drill-down for a clicked day or filter."""
    scope = await _scope(user, project_ids, start, end, tz)
    lo, hi = (day, day) if day else (scope.start, scope.end)
    return await _request_rows(scope, _usage_filters(scope, lo, hi, feature, model, user_id), limit)


@router.get("/insights/usage/export.csv")
async def usage_export(
    project_ids: str | None = None,
    start: date | None = None,
    end: date | None = None,
    tz: str = "UTC",
    feature: str | None = None,
    model: str | None = None,
    user_id: str | None = None,
    user: CurrentUser = Depends(get_current_user),
) -> StreamingResponse:
    scope = await _scope(user, project_ids, start, end, tz)
    rows = await _request_rows(scope, _usage_filters(scope, scope.start, scope.end, feature, model, user_id), 50_000)
    out = io.StringIO()
    fields = ["time", "project", "user", "feature", "model", "prompt_tokens", "completion_tokens",
              "latency_ms", "status", "estimated", "cost"]
    writer = csv.DictWriter(out, fieldnames=fields)
    writer.writeheader()
    for r in rows:
        writer.writerow({**r, "time": r["time"].isoformat(), "cost": f"{r['cost']:.6f}"})
    name = f"devlens-usage-{scope.start}-{scope.end}.csv"
    return StreamingResponse(
        iter([out.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


# ---------- prices and budgets ----------


class PriceIn(BaseModel):
    model: str = Field(min_length=1, max_length=100)
    input_per_1k: float = Field(ge=0, le=1000)
    output_per_1k: float = Field(ge=0, le=1000)


class BudgetIn(BaseModel):
    # Stored to the cent; anything smaller would round to "no budget" without telling anyone.
    monthly_budget_usd: float | None = Field(default=None, ge=0.01, le=10_000_000)
    monthly_token_budget: int | None = Field(default=None, ge=1, le=10**13)


async def available_models() -> list[str]:
    """Models installed in Ollama. Empty if Ollama is unreachable; callers degrade gracefully."""
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            res = await client.get(f"{settings.OLLAMA_BASE_URL}/api/tags")
            res.raise_for_status()
            return sorted(m["name"] for m in res.json().get("models", []))
    except (httpx.HTTPError, ValueError, KeyError):
        return []


@router.get("/insights/models")
async def list_models(user: CurrentUser = Depends(get_current_user)) -> dict:
    names = await available_models()
    return {
        "default": settings.OLLAMA_MODEL,
        "chat": [n for n in names if "embed" not in n],
        "embedding": [n for n in names if "embed" in n],
    }


@router.get("/projects/{project_id}/model-prices")
async def get_prices(project_id: str, user: CurrentUser = Depends(get_current_user)) -> list[dict]:
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        prices = {p.model: p for p in await session.scalars(select(ModelPrice).where(ModelPrice.project_id == project_id))}
        used = set((await session.scalars(
            select(ModelUsage.model).where(ModelUsage.project_id == project_id).distinct()
        )).all())
    models = set(prices) | used | set(await available_models()) | {
        model_key(settings.OLLAMA_MODEL), model_key(settings.OLLAMA_EMBED_MODEL)
    }
    return [
        {
            "model": m,
            "input_per_1k": float(prices[m].input_per_1k) if m in prices else 0.0,
            "output_per_1k": float(prices[m].output_per_1k) if m in prices else 0.0,
            "used": m in used,
        }
        for m in sorted(models)
    ]


@router.put("/projects/{project_id}/model-prices")
async def set_prices(
    project_id: str, body: list[PriceIn], user: CurrentUser = Depends(get_current_user)
) -> list[dict]:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="admin")
    async with SessionLocal() as session:
        for p in body:
            values = dict(input_per_1k=p.input_per_1k, output_per_1k=p.output_per_1k, updated_at=func.now())
            await session.execute(
                insert(ModelPrice)
                .values(project_id=project_id, model=model_key(p.model), **values)
                .on_conflict_do_update(index_elements=["project_id", "model"], set_=values)
            )
        await session.commit()
    return await get_prices(project_id, user)


@router.patch("/projects/{project_id}/budget")
async def set_budget(project_id: str, body: BudgetIn, user: CurrentUser = Depends(get_current_user)) -> dict:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="admin")
    async with SessionLocal() as session:
        project = await session.get(Project, project_id)
        project.monthly_budget_usd = body.monthly_budget_usd
        project.monthly_token_budget = body.monthly_token_budget
        # A new budget gets fresh alerts.
        project.budget_alert_sent = None
        await session.commit()
    return body.model_dump()


# ---------- quality ----------


@router.get("/insights/quality")
async def quality_insights(
    project_ids: str | None = None,
    start: date | None = None,
    end: date | None = None,
    tz: str = "UTC",
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    scope = await _scope(user, project_ids, start, end, tz)
    day = local_day(AnswerFeedback.created_at, scope.tz)

    def window(lo: date, hi: date):
        return [AnswerFeedback.project_id.in_(scope.project_ids or [""]), day >= lo, day <= hi]

    prev_end = scope.start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=scope.days - 1)
    up = func.count().filter(AnswerFeedback.rating == 1)
    down = func.count().filter(AnswerFeedback.rating == -1)

    async with SessionLocal() as session:
        current = (await session.execute(select(up, down).where(*window(scope.start, scope.end)))).one()
        previous = (await session.execute(select(up, down).where(*window(prev_start, prev_end)))).one()
        daily = (await session.execute(
            select(day, up, down).where(*window(scope.start, scope.end)).group_by(day).order_by(day)
        )).all()
        by_target = (await session.execute(
            select(AnswerFeedback.target_type, up, down).where(*window(scope.start, scope.end))
            .group_by(AnswerFeedback.target_type)
        )).all()
        reasons = (await session.execute(
            select(func.coalesce(AnswerFeedback.reason, "unspecified"), func.count())
            .where(*window(scope.start, scope.end), AnswerFeedback.rating == -1)
            .group_by(AnswerFeedback.reason).order_by(func.count().desc())
        )).all()
        negatives = (await session.scalars(
            select(AnswerFeedback).where(*window(scope.start, scope.end), AnswerFeedback.rating == -1)
            .order_by(AnswerFeedback.created_at.desc()).limit(25)
        )).all()
        recent = await _describe_negatives(session, scope, negatives)

    def rate(u: int, d: int) -> float | None:
        return u / (u + d) if u + d else None

    return {
        "range": {"start": scope.start, "end": scope.end},
        "totals": {"up": current[0], "down": current[1], "ratings": current[0] + current[1],
                   "up_rate": rate(*current)},
        "previous": {"up": previous[0], "down": previous[1], "up_rate": rate(*previous)},
        "daily": [{"date": d, "up": u, "down": dn, "up_rate": rate(u, dn)} for d, u, dn in daily],
        "by_target": [{"target_type": t, "up": u, "down": dn, "up_rate": rate(u, dn)} for t, u, dn in by_target],
        "reasons": [{"reason": r, "count": n} for r, n in reasons],
        "recent_negative": recent,
        "projects": [
            {"id": pid, "name": scope.names[pid], "admin": pid in scope.admin_ids} for pid in scope.project_ids
        ],
    }


async def _describe_negatives(session, scope: Scope, negatives) -> list[dict]:
    """Thumbs-downs with as much context as the requester may see.

    Chats are private: only their author sees the answer text. Comments are written for
    reviewers, so project admins see them too.
    """
    chat_ids = [f.target_id for f in negatives if f.target_type == "chat_message"]
    run_ids = [f.target_id for f in negatives if f.target_type == "debug_run"]
    chats = {
        m.id: (m, c) for m, c in (await session.execute(
            select(ChatMessage, Conversation).join(Conversation, Conversation.id == ChatMessage.conversation_id)
            .where(ChatMessage.id.in_(chat_ids or [""]))
        )).all()
    }
    runs = {r.id: r for r in await session.scalars(select(DebugRun).where(DebugRun.id.in_(run_ids or [""])))}
    emails = await _emails(session, {f.user_id for f in negatives})

    out = []
    for f in negatives:
        mine = f.user_id == scope.user_id
        admin = f.project_id in scope.admin_ids
        item = {
            "id": f.id,
            "project_id": f.project_id,
            "project": scope.names.get(f.project_id, ""),
            "target_type": f.target_type,
            "target_id": f.target_id,
            "reason": f.reason,
            "comment": f.comment if mine or admin else None,
            "user": _label(f.user_id if (mine or admin) else OTHERS, scope.user_id, emails),
            "created_at": f.created_at,
            "excerpt": None,
            "conversation_id": None,
        }
        if f.target_type == "chat_message" and f.target_id in chats and mine:
            message, conversation = chats[f.target_id]
            item["excerpt"] = message.content[:EXCERPT_CHARS]
            item["conversation_id"] = conversation.id
        elif f.target_type == "debug_run" and f.target_id in runs:
            # Debug runs are shared across the project, so any member may see the question.
            item["excerpt"] = runs[f.target_id].sanitized_question[:EXCERPT_CHARS]
        out.append(item)
    return out
