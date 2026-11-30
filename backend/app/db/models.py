import uuid
from datetime import date, datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core.config import settings


def _uuid() -> str:
    return str(uuid.uuid4())


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    # Stored lowercased so lookups are case-insensitive.
    email: Mapped[str] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    # Tokens issued before this are rejected, so a password reset signs out every session.
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Same, for "sign out everywhere" without a password change.
    sessions_revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Shown to project members only; never sent to a model.
    display_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Notifications by email as well as in the app (the bell). Account emails always go.
    email_notifications: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # A short email each morning: tasks due, reviews waiting, open incidents.
    daily_digest: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(200))
    # Monthly soft limits; admins are emailed at 80% and 100%. Null means no budget.
    monthly_budget_usd: Mapped[float | None] = mapped_column(Numeric(12, 2), nullable=True)
    monthly_token_budget: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # "YYYY-MM:80" / "YYYY-MM:100": the last alert sent, so each fires once a month.
    budget_alert_sent: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Whether members' AI tools (Claude Code, Cursor...) may read this project over MCP.
    # Off by default: it sends redacted project knowledge to a model outside DevLens.
    mcp_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Who's paged when an incident opens (a member of the project), if anyone.
    oncall_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class ProjectMember(Base):
    __tablename__ = "project_members"

    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(String(32), default="member")  # admin | member | viewer


class Document(Base):
    """A sanitized source document. Raw uploads are never stored."""

    __tablename__ = "documents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    source_type: Mapped[str] = mapped_column(String(32))  # chat | log | code | doc
    title: Mapped[str] = mapped_column(String(300))
    sanitized_content: Mapped[str] = mapped_column(Text)
    # Null for documents imported before uploaders were recorded; only admins can delete those.
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Set for documents synced from a connector; they're replaced or removed by the next sync.
    connector_id: Mapped[str | None] = mapped_column(
        ForeignKey("connectors.id", ondelete="CASCADE"), nullable=True, index=True
    )
    # The item's id in the source (a Slack channel-day, a Jira key, a file path).
    external_id: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Link back to the source, when it has one.
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Of the text before redaction, so unchanged items aren't redacted and embedded again.
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (UniqueConstraint("connector_id", "external_id", name="uq_documents_connector_external"),)


class Connector(Base):
    """A source DevLens syncs from: Slack, GitHub, Jira, Google Drive or a local code folder."""

    __tablename__ = "connectors"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(32))  # slack | github | jira | gdrive | code
    name: Mapped[str] = mapped_column(String(200))
    # Non-secret settings: channels, repository, JQL, folder.
    config: Mapped[dict] = mapped_column(JSONB, default=dict)
    # Tokens and keys, encrypted (app/connectors/secrets.py). Never returned by the API.
    secret: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Where the last sync got to, so the next one fetches only what changed.
    cursor: Mapped[dict] = mapped_column(JSONB, default=dict)
    auto_sync: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(16), default="idle")  # idle | queued | syncing | ok | error
    progress: Mapped[str | None] = mapped_column(String(200), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PendingImport(Base):
    """A sanitized import awaiting review. The raw upload is never stored."""

    __tablename__ = "pending_imports"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(String(64))
    source_type: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(300))
    sanitized_content: Mapped[str] = mapped_column(Text)
    # Redaction counts by entity type; never the redacted values.
    findings: Mapped[dict] = mapped_column(JSONB, default=dict)
    # Keyed hashes of the chat participants' names, kept on confirm (see ProjectNameHash).
    name_hashes: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Chunk(Base):
    __tablename__ = "chunks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    # Denormalized so retrieval can filter by project without a join.
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(Vector(settings.EMBEDDING_DIM))


class DebugRun(Base):
    __tablename__ = "debug_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(String(64))
    sanitized_question: Mapped[str] = mapped_column(Text)
    # running | supported | insufficient_evidence | error | abandoned
    status: Mapped[str] = mapped_column(String(32), index=True)
    report: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # quick: the fixed debug graph. investigate: the agent that picks its own tools first.
    mode: Mapped[str] = mapped_column(String(16), default="quick", server_default="quick")
    # The agent's tool calls, for showing how it got there: [{tool, input, summary}].
    steps: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    # The question's embedding, filled in lazily to spot recurring problems (app/learning).
    question_embedding: Mapped[list[float] | None] = mapped_column(Vector(settings.EMBEDDING_DIM), nullable=True,
                                                                   deferred=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProjectInvite(Base):
    """An emailed invitation. Only a hash of the token is stored."""

    __tablename__ = "project_invites"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    email: Mapped[str] = mapped_column(String(320))
    role: Mapped[str] = mapped_column(String(32))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    invited_by: Mapped[str] = mapped_column(String(36))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PasswordResetToken(Base):
    __tablename__ = "password_reset_tokens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Conversation(Base):
    """A chat thread. Private to the user who started it."""

    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ChatMessage(Base):
    """Sanitized chat content: user messages at the API boundary, answers as they stream."""

    __tablename__ = "chat_messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(16))  # user | assistant
    content: Mapped[str] = mapped_column(Text)
    citations: Mapped[list] = mapped_column(JSONB, default=list)
    # Follow-up questions offered after an answer.
    suggestions: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AuditEvent(Base):
    """Metadata-only audit trail. Never store content here."""

    __tablename__ = "audit_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64))
    details: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RefreshToken(Base):
    """Rotating refresh tokens. Reusing a rotated token revokes its whole family."""

    __tablename__ = "refresh_tokens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    family_id: Mapped[str] = mapped_column(String(36), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ModelUsage(Base):
    """One model call: tokens and timing only, never content."""

    __tablename__ = "model_usage"
    __table_args__ = (Index("ix_model_usage_project_created", "project_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # chat | debug_analysis | claim_check | embedding | eval
    feature: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(100))
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16))  # ok | error | timeout
    # Embedding token counts are estimated from text length: Ollama doesn't report them.
    estimated: Mapped[bool] = mapped_column(Boolean, default=False)
    ref_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ModelPrice(Base):
    """Admin-set price per 1K tokens, per project. Missing means free (local models)."""

    __tablename__ = "model_prices"

    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    model: Mapped[str] = mapped_column(String(100), primary_key=True)
    input_per_1k: Mapped[float] = mapped_column(Numeric(12, 6), default=0)
    output_per_1k: Mapped[float] = mapped_column(Numeric(12, 6), default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AnswerFeedback(Base):
    """A thumbs up/down on a chat answer or debug report. One per user per answer."""

    __tablename__ = "answer_feedback"
    __table_args__ = (UniqueConstraint("user_id", "target_type", "target_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    target_type: Mapped[str] = mapped_column(String(16))  # chat_message | debug_run
    target_id: Mapped[str] = mapped_column(String(36))
    rating: Mapped[int] = mapped_column(SmallInteger)  # 1 or -1
    reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)  # sanitized
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EvalQuestion(Base):
    """A saved test question, re-asked on every evaluation run."""

    __tablename__ = "eval_questions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    question: Mapped[str] = mapped_column(Text)  # sanitized
    expected_keywords: Mapped[list] = mapped_column(JSONB, default=list)
    expected_document_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # manual | auto:rated (a debug answer rated helpful) | auto:postmortem (one written from it)
    origin: Mapped[str] = mapped_column(String(32), default="manual", server_default="manual")
    # The debug run an automatic question came from (one question per run).
    source_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_by: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EvalRun(Base):
    __tablename__ = "eval_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    model: Mapped[str] = mapped_column(String(100))
    # Hash of the chat prompt, so results from different prompt versions aren't compared blindly.
    prompt_version: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16))  # running | done | error
    total: Mapped[int] = mapped_column(Integer, default=0)
    completed: Mapped[int] = mapped_column(Integer, default=0)
    passed: Mapped[int] = mapped_column(Integer, default=0)
    avg_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    avg_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    started_by: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EvalResult(Base):
    __tablename__ = "eval_results"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    run_id: Mapped[str] = mapped_column(ForeignKey("eval_runs.id", ondelete="CASCADE"), index=True)
    question_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text)
    citations: Mapped[list] = mapped_column(JSONB, default=list)
    checks: Mapped[dict] = mapped_column(JSONB, default=dict)
    score: Mapped[float] = mapped_column(Float)
    passed: Mapped[bool] = mapped_column(Boolean)
    latency_ms: Mapped[int] = mapped_column(Integer)
    tokens: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Incident(Base):
    __tablename__ = "incidents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200))  # sanitized
    status: Mapped[str] = mapped_column(String(16), default="open")  # open | resolved
    severity: Mapped[str | None] = mapped_column(String(16), nullable=True)  # low | medium | high | critical
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)  # sanitized model output
    # The documents the timeline is built from.
    document_ids: Mapped[list] = mapped_column(JSONB, default=list)
    generation_status: Mapped[str] = mapped_column(String(16), default="idle")  # idle | running | done | error
    progress: Mapped[int] = mapped_column(Integer, default=0)
    total: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class IncidentEvent(Base):
    """One timeline entry. Model-extracted entries quote their source verbatim."""

    __tablename__ = "incident_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    incident_id: Mapped[str] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    # As written in the source ("[3:39 pm, 5/10/2026]"); parsed only when unambiguous.
    time_text: Mapped[str | None] = mapped_column(String(64), nullable=True)
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    actor: Mapped[str | None] = mapped_column(String(100), nullable=True)  # usually a <PERSON_n> placeholder
    # report | investigation | change | deploy | fix | decision | resolution | communication | other
    event_type: Mapped[str] = mapped_column(String(20))
    description: Mapped[str] = mapped_column(Text)
    document_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    chunk_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    # model | manual | system (added by DevLens from a linked debug run, fix or CI run; kept on rebuild)
    source: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DigestSubscription(Base):
    """Opt-out: members get the weekly digest unless a row says otherwise."""

    __tablename__ = "digest_subscriptions"

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean)


class Digest(Base):
    __tablename__ = "digests"
    # Weekly digests are unique per period, which also stops two workers sending the same one.
    __table_args__ = (UniqueConstraint("project_id", "period_start", "kind"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # weekly | preview
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(16))  # generating | ready | error
    content: Mapped[dict] = mapped_column(JSONB, default=dict)
    requested_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    sent_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProjectNameHash(Base):
    """Keyed hashes of people's names seen in a project's chat imports.

    Lets text typed later (questions, incident notes, comments) be checked for those names
    without storing the names. Short names can be guessed from a hash by trying a list of
    names, so this is a safeguard for redaction, not a secret store.
    """

    __tablename__ = "project_name_hashes"

    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    name_hash: Mapped[str] = mapped_column(String(64), primary_key=True)


class EmailChangeToken(Base):
    """A pending email change, confirmed from a link sent to the new address."""

    __tablename__ = "email_change_tokens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    new_email: Mapped[str] = mapped_column(String(320))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Postmortem(Base):
    """What happened, why, how it was fixed, and what to do so it doesn't happen again.

    Published postmortems are mirrored into a knowledge document (source_type "postmortem"),
    so Chat and Debug cite them and "Find a fix" can match new problems against them.
    Every text field is sanitized before it's stored.
    """

    __tablename__ = "postmortems"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    # The incident it was written from, if any; one postmortem per incident.
    incident_id: Mapped[str | None] = mapped_column(
        ForeignKey("incidents.id", ondelete="SET NULL"), nullable=True, unique=True
    )
    # Or the debug analysis / fix pull request it was written from; one postmortem each.
    debug_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("debug_runs.id", ondelete="SET NULL"), nullable=True
    )
    fix_id: Mapped[str | None] = mapped_column(ForeignKey("action_requests.id", ondelete="SET NULL"), nullable=True)
    title: Mapped[str] = mapped_column(String(200))
    severity: Mapped[str | None] = mapped_column(String(16), nullable=True)  # low | medium | high | critical
    status: Mapped[str] = mapped_column(String(16), default="draft")  # draft | published
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    impact: Mapped[str | None] = mapped_column(Text, nullable=True)
    root_cause: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolution: Mapped[str | None] = mapped_column(Text, nullable=True)
    lessons: Mapped[str | None] = mapped_column(Text, nullable=True)
    # [{"text": "...", "done": false}]
    action_items: Mapped[list] = mapped_column(JSONB, default=list)
    # Services or components involved, for matching ("checkout", "postgres").
    tags: Mapped[list] = mapped_column(JSONB, default=list)
    # The knowledge document a published postmortem is searchable as.
    document_id: Mapped[str | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )
    generation_status: Mapped[str] = mapped_column(String(16), default="idle")  # idle | running | done | error
    created_by: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class IssueLink(Base):
    """A GitHub or Jira issue someone created from a DevLens answer, so it isn't filed twice."""

    __tablename__ = "issue_links"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    connector_id: Mapped[str | None] = mapped_column(ForeignKey("connectors.id", ondelete="SET NULL"), nullable=True)
    # debug_run | chat_message | postmortem; item is a cause or action-item index, -1 for the whole thing.
    source_kind: Mapped[str] = mapped_column(String(32))
    source_id: Mapped[str] = mapped_column(String(36))
    item: Mapped[int] = mapped_column(Integer, default=-1)
    provider: Mapped[str] = mapped_column(String(16))  # github | jira
    key: Mapped[str] = mapped_column(String(64))  # "#42" or "OPS-12"
    url: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(String(300))
    created_by: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_issue_links_source", "source_kind", "source_id"),)


class ApiToken(Base):
    """A personal access token for DevLens's MCP server. Only a hash is stored.

    It acts as its owner, so it reaches exactly the projects they're a member of, and only
    those whose admin turned MCP access on.
    """

    __tablename__ = "api_tokens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    # The first characters, so people can tell their tokens apart.
    prefix: Mapped[str] = mapped_column(String(16))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ActionRequest(Base):
    """Something the agent wants to do outside DevLens (file an issue), waiting for a person.

    The run's graph is paused at the request (a LangGraph interrupt, with its checkpoint kept)
    until someone approves or rejects it; nothing happens without that decision. The payload is
    redacted, like everything else that's stored.
    """

    __tablename__ = "action_requests"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    # The run that proposed it; none for a fix proposed from a chat answer.
    run_id: Mapped[str | None] = mapped_column(ForeignKey("debug_runs.id", ondelete="CASCADE"), index=True, nullable=True)
    kind: Mapped[str] = mapped_column(String(32))  # create_issue | open_pr
    # pending | approved | rejected | done | failed | expired
    status: Mapped[str] = mapped_column(String(16))
    payload: Mapped[dict] = mapped_column(JSONB)
    result: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    requested_by: Mapped[str] = mapped_column(String(36))
    decided_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class IncidentLink(Base):
    """What an incident is about: a debug run, a chat answer, a fix pull request or a CI run.

    Linked things keep the incident up to date: a fix moving along (opened, merged, deployed,
    deploy failed) or its error coming back adds timeline events by itself.
    """

    __tablename__ = "incident_links"
    __table_args__ = (UniqueConstraint("incident_id", "kind", "ref_id", name="uq_incident_links"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    incident_id: Mapped[str] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(16))  # debug_run | chat_message | fix | ci_run
    ref_id: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Notification(Base):
    """Something a person should know about: a fix to review, a deploy that failed, an incident.

    Text is redacted like everything else stored; `link` is a path in the app.
    """

    __tablename__ = "notifications"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    project_id: Mapped[str | None] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=True)
    kind: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    link: Mapped[str | None] = mapped_column(String(500), nullable=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TeamChannel(Base):
    """A team chat channel in a project. Every project has #general."""

    __tablename__ = "team_channels"
    __table_args__ = (UniqueConstraint("project_id", "name", name="uq_team_channels_name"),
                      UniqueConstraint("project_id", "dm_key", name="uq_team_channels_dm"))

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(60))
    topic: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # channel | dm. A direct message's dm_key is its two members' ids, sorted, joined by ":".
    kind: Mapped[str] = mapped_column(String(8), default="channel", server_default="channel")
    dm_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    # An incident's own room.
    incident_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class TeamMessage(Base):
    """A team chat message. Team chat keeps teammates' names readable but redacts secrets,
    emails and phone numbers; the agent only ever reads a fully redacted copy."""

    __tablename__ = "team_messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    channel_id: Mapped[str] = mapped_column(ForeignKey("team_channels.id", ondelete="CASCADE"))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    # None: written by the DevLens agent.
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    body: Mapped[str] = mapped_column(Text)
    # User ids mentioned (they're notified); "devlens" calls the agent.
    mentions: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    # An action the agent proposes, waiting for a member to confirm:
    # {"type", "params", "summary", "status": pending|done|cancelled|failed, "result", "by"}
    action: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    reply_to: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # In a thread: the message that started it. Thread replies stay out of the channel's flow.
    thread_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # {"👍": [user_id, …]}
    reactions: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    # Deleted messages keep their place ("message deleted") but lose their text and files.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TeamAttachment(Base):
    """A file shared in team chat. Seen only by project members, never read by a model.

    Uploaded first (message_id empty), then attached when the message is sent; uploads never
    attached are removed after a day. Text files have secrets redacted before they're stored.
    """

    __tablename__ = "team_attachments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    channel_id: Mapped[str] = mapped_column(ForeignKey("team_channels.id", ondelete="CASCADE"))
    message_id: Mapped[str | None] = mapped_column(ForeignKey("team_messages.id", ondelete="CASCADE"), nullable=True,
                                                   index=True)
    user_id: Mapped[str] = mapped_column(String(36))
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    size: Mapped[int] = mapped_column(Integer)
    data: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TeamRead(Base):
    """Up to when someone has read a channel, for unread counts."""

    __tablename__ = "team_reads"

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    channel_id: Mapped[str] = mapped_column(ForeignKey("team_channels.id", ondelete="CASCADE"), primary_key=True)
    last_read_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Task(Base):
    """Someone asked to do something: from a team message, the agent, an incident or a fix."""

    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(300))
    assignee_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    priority: Mapped[str] = mapped_column(String(8), default="normal", server_default="normal")  # low | normal | high
    # open → in_progress → in_review → done (approved by whoever set it, or an admin); or cancelled.
    status: Mapped[str] = mapped_column(String(16), default="open", server_default="open")
    # The assignee asked for more time: the date they asked for and why, until it's decided.
    extension_due: Mapped[date | None] = mapped_column(Date, nullable=True)
    extension_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    source_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)  # team_message | incident | fix
    source_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # Last day a due/overdue reminder went out, so it's once a day.
    reminded_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TaskEvent(Base):
    """A task's history: who did what (started, sent for review, approved, asked for more time…)
    and the updates people post on it."""

    __tablename__ = "task_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    kind: Mapped[str] = mapped_column(String(32))
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    data: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
