from pydantic import BaseModel, Field


class EvidenceReference(BaseModel):
    document_id: str
    chunk_id: str
    excerpt: str


class RootCause(BaseModel):
    cause: str
    confidence: float = Field(ge=0, le=1)
    explanation: str
    evidence: list[EvidenceReference]


class DebuggingReport(BaseModel):
    summary: str
    likely_causes: list[RootCause]
    suggested_fixes: list[str]
    verification_steps: list[str]
    limitations: list[str]


class ClaimJudgment(BaseModel):
    supported: bool
    reason: str


class TimelineEvent(BaseModel):
    time: str | None = None
    iso_time: str | None = None
    actor: str | None = None
    type: str = "other"
    description: str
    excerpt: str


class TimelineExtraction(BaseModel):
    events: list[TimelineEvent] = Field(default_factory=list)


class DigestItem(BaseModel):
    text: str
    source: int
    excerpt: str


class DigestExtraction(BaseModel):
    issues: list[DigestItem] = Field(default_factory=list)
    decisions: list[DigestItem] = Field(default_factory=list)
    open_questions: list[DigestItem] = Field(default_factory=list)


class PostmortemDraft(BaseModel):
    summary: str = ""
    impact: str = ""
    root_cause: str = ""
    resolution: str = ""
    lessons: str = ""
    action_items: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
