// Typed client for the DevLens API. Every response here is already sanitized server-side.

export type Role = "admin" | "member" | "viewer";

const ROLE_RANK: Record<Role, number> = { viewer: 0, member: 1, admin: 2 };
export const atLeast = (role: Role, min: Role) => ROLE_RANK[role] >= ROLE_RANK[min];

export interface Project {
  id: string;
  name: string;
  role: Role;
  created_at: string;
  // Whether members' AI tools may read this project over MCP.
  mcp_enabled?: boolean;
  /** Who's paged when an incident opens. */
  oncall_user_id?: string | null;
}

/** Ctrl+K: something found by its name or title. */
export interface SearchHit {
  kind: "project" | "channel" | "task" | "incident" | "document" | "chat";
  id: string; title: string; project_id: string; project: string; link: string;
}

export interface AuditItem {
  id: string; project_id: string; project: string; user_id: string; who: string; action: string;
  details: Record<string, unknown>; created_at: string;
}

export interface Member {
  user_id: string;
  email: string;
  display_name?: string | null;
  role: Role;
}

export interface MyProject {
  id: string;
  name: string;
  role: Role;
  digest: boolean;
}

export type EventType =
  | "report"
  | "investigation"
  | "change"
  | "deploy"
  | "fix"
  | "decision"
  | "resolution"
  | "communication"
  | "other";

export interface IncidentEvent {
  id: string;
  position: number;
  time_text: string | null;
  occurred_at: string | null;
  actor: string | null;
  event_type: EventType;
  description: string;
  document_id: string | null;
  excerpt: string | null;
  // system: added by DevLens from a linked debug run, fix or CI run (kept when the timeline is rebuilt)
  source: "model" | "manual" | "system";
}

export type IncidentSourceKind = "debug_run" | "chat_message" | "fix" | "ci_run";

export interface Incident {
  id: string;
  title: string;
  status: "open" | "resolved";
  severity: "low" | "medium" | "high" | "critical" | null;
  summary: string | null;
  document_ids: string[];
  generation_status: "idle" | "running" | "done" | "error";
  progress: number;
  total: number;
  created_by: string;
  created_at: string;
  updated_at: string;
  resolved_at: string | null;
  event_count: number;
}

export interface DigestItem {
  text: string;
  excerpt: string;
  document_id: string;
  title: string;
}

export interface Digest {
  id: string;
  kind: "weekly" | "preview";
  period_start: string;
  period_end: string;
  status: "generating" | "ready" | "error";
  sent_count: number;
  created_at: string;
  content: {
    project_name?: string;
    new_documents?: { id: string; title: string; source_type: string }[];
    questions?: number;
    debug_runs?: number;
    unanswered?: number;
    knowledge_gaps?: string[];
    feedback?: { up: number; down: number };
    incidents?: { opened: string[]; resolved: string[]; open: number };
    issues?: DigestItem[];
    decisions?: DigestItem[];
    open_questions?: DigestItem[];
    quiet?: boolean;
  };
}

export interface Overview {
  range: { start: string; end: string };
  role: Role;
  current: { questions: number; debug_runs: number; up: number; down: number; helpful_rate: number | null };
  previous: { questions: number; debug_runs: number; up: number; down: number; helpful_rate: number | null };
  daily: { date: string; chat: number; debug: number }[];
  knowledge: { documents: number; chunks: number; last_import: string | null; by_type: { source_type: string; count: number }[] };
  incidents: {
    open: number;
    items: { id: string; title: string; severity: string | null; events: number; generation_status: string; updated_at: string }[];
  };
  gaps: { count: number; uncited_chat_answers: number; items: { run_id: string; question: string; created_at: string }[] };
  budget: { month_tokens: number; month_cost: number; budget_usd: number | null; token_budget: number | null };
  activity: { action: string; user: string; created_at: string }[];
  digest: {
    subscribed: boolean;
    schedule: { weekday: number; hour: number; timezone: string };
    latest: Digest | null;
  };
}

export interface DocumentSummary {
  id: string;
  title: string;
  source_type: string;
  chunk_count: number;
  created_by: string | null;
  created_at: string;
  connector_id?: string | null;
  url?: string | null;
}

export interface Invite {
  id: string;
  email: string;
  role: Role;
  expires_at: string;
}

export interface InvitePreview {
  project_name: string;
  email: string;
  role: Role;
  invited_by: string | null;
  account_exists: boolean;
}

export interface AuditEvent {
  action: string;
  user_id: string;
  user_email: string | null;
  details: Record<string, unknown>;
  created_at: string;
}

export interface Conversation {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
}

export interface Citation {
  n: number;
  document_id: string;
  chunk_id: string;
  title: string;
  excerpt: string;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  citations: Citation[];
  suggestions: string[];
  feedback?: Feedback;
  created_at: string;
}

export type ChatStep = "privacy" | "search" | "read" | "write" | "cite";

export interface ImportPreview {
  id: string;
  title: string;
  source_type: string;
  sanitized_content: string;
  findings: Record<string, number>;
  expires_at: string;
}

export interface EvidenceReference {
  document_id: string;
  chunk_id: string;
  excerpt: string;
  // Set by the investigation agent; live tool results (CI/CD, incidents) have no document.
  title?: string | null;
}

export interface RootCause {
  cause: string;
  confidence: number;
  explanation: string;
  evidence: EvidenceReference[];
  claim_check?: "supported" | "unchecked";
}

export interface DebuggingReport {
  summary: string;
  likely_causes: RootCause[];
  suggested_fixes: string[];
  verification_steps: string[];
  limitations: string[];
}

// awaiting_approval: an investigation paused until someone approves or rejects what the agent proposed.
export type RunStatus = "running" | "awaiting_approval" | "supported" | "insufficient_evidence" | "error" | "abandoned";

export type DebugMode = "quick" | "investigate";

export type AgentTool =
  | "search"
  | "search_code"
  | "search_history"
  | "read_document"
  | "ci_status"
  | "incidents"
  | "past_postmortems";

/** One tool the investigation agent used. thought is absent for the opening steps it always takes. */
export interface AgentStep {
  n: number;
  tool: AgentTool;
  label: string;
  input: string;
  thought: string | null;
  summary?: string;
  sources?: string[];
}

export interface DebugResult {
  run_id: string;
  status: RunStatus;
  report: DebuggingReport | null;
  mode?: DebugMode;
  steps?: AgentStep[] | null;
}

export interface DebugRun extends DebugResult {
  question: string;
  user_id: string;
  feedback?: Feedback;
  created_at: string;
  /** Failed or interrupted, with its checkpoint saved: it can carry on from the failed step. */
  resumable?: boolean;
}

export type Feedback = { rating: 1 | -1; reason: FeedbackReason | null } | null;
export type FeedbackReason = "wrong" | "not_grounded" | "incomplete" | "privacy" | "other";

export interface UsageRow {
  key: string;
  label?: string;
  requests: number;
  tokens: number;
  cost: number;
  avg_latency_ms: number;
}

export interface UsageTotals {
  requests: number;
  prompt_tokens: number;
  completion_tokens: number;
  tokens: number;
  cost: number;
  avg_latency_ms: number | null;
  p95_latency_ms: number | null;
  error_rate: number;
}

export interface Budget {
  project_id: string;
  name: string;
  admin: boolean;
  month_tokens: number;
  month_cost: number;
  budget_usd: number | null;
  token_budget: number | null;
}

export interface InsightProject {
  id: string;
  name: string;
  admin: boolean;
}

export interface UsageInsights {
  range: { start: string; end: string; previous_start: string; previous_end: string };
  totals: UsageTotals;
  previous: UsageTotals;
  daily: { date: string; feature: string; requests: number; tokens: number; cost: number }[];
  by_feature: UsageRow[];
  by_model: UsageRow[];
  by_project: UsageRow[];
  by_user: UsageRow[];
  budgets: Budget[];
  projects: InsightProject[];
  options: { models: string[]; features: string[]; users: { id: string; label: string }[] };
}

export interface UsageRequest {
  time: string;
  project: string;
  user: string;
  feature: string;
  model: string;
  prompt_tokens: number;
  completion_tokens: number;
  latency_ms: number;
  status: string;
  estimated: boolean;
  cost: number;
}

export interface NegativeFeedback {
  id: string;
  project_id: string;
  project: string;
  target_type: "chat_message" | "debug_run";
  target_id: string;
  reason: FeedbackReason | "unspecified" | null;
  comment: string | null;
  user: string;
  created_at: string;
  excerpt: string | null;
  conversation_id: string | null;
}

export interface QualityInsights {
  range: { start: string; end: string };
  totals: { up: number; down: number; ratings: number; up_rate: number | null };
  previous: { up: number; down: number; up_rate: number | null };
  daily: { date: string; up: number; down: number; up_rate: number | null }[];
  by_target: { target_type: string; up: number; down: number; up_rate: number | null }[];
  reasons: { reason: string; count: number }[];
  recent_negative: NegativeFeedback[];
  projects: InsightProject[];
}

export interface ModelPrice {
  model: string;
  input_per_1k: number;
  output_per_1k: number;
  used: boolean;
}

export interface EvalQuestion {
  id: string;
  question: string;
  expected_keywords: string[];
  expected_document_id: string | null;
  created_at: string;
  /** manual, or auto:rated / auto:postmortem (saved from a confirmed debug answer). */
  origin?: string;
}

export interface EvalRun {
  id: string;
  model: string;
  prompt_version: string;
  status: "running" | "done" | "error";
  total: number;
  completed: number;
  passed: number;
  avg_score: number | null;
  avg_latency_ms: number | null;
  total_tokens: number;
  created_at: string;
  finished_at: string | null;
}

export interface EvalResult {
  id: string;
  question: string;
  answer: string;
  citations: Citation[];
  checks: { cited: boolean; keywords: Record<string, boolean>; expected_document: boolean | null };
  score: number;
  passed: boolean;
  latency_ms: number;
  tokens: number;
}

export interface InsightFilters {
  project_ids?: string[];
  start: string;
  end: string;
  feature?: string;
  model?: string;
  user_id?: string;
}

function query(params: Record<string, string | string[] | undefined>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (Array.isArray(v)) {
      if (v.length) q.set(k, v.join(","));
    } else if (v) q.set(k, v);
  }
  q.set("tz", Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC");
  return q.toString();
}

const filterParams = (f: InsightFilters) => ({ ...f, project_ids: f.project_ids });

export interface User {
  id: string;
  email: string;
  display_name?: string | null;
  /** Notifications by email too, not just the bell. */
  email_notifications?: boolean;
  /** A short email each morning: due tasks, reviews, incidents. */
  daily_digest?: boolean;
  created_at?: string | null;
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

const TOKEN_KEY = "devlens.token";
// Not a secret: only says a refresh cookie may exist, so signed-out visits skip a pointless 401.
const SESSION_HINT = "devlens.session";

export const sessionHint = {
  get: () => {
    try {
      return localStorage.getItem(SESSION_HINT) === "1";
    } catch {
      return true;
    }
  },
  set: (on: boolean) => {
    try {
      if (on) localStorage.setItem(SESSION_HINT, "1");
      else localStorage.removeItem(SESSION_HINT);
    } catch {
      // Storage blocked: refresh is simply always attempted.
    }
  },
};

// sessionStorage: survives a reload but not closing the tab, which limits how long a stolen token is useful.
export const tokenStore = {
  get: (): string | null => {
    try {
      return sessionStorage.getItem(TOKEN_KEY);
    } catch {
      return null;
    }
  },
  set: (token: string | null) => {
    try {
      if (token) sessionStorage.setItem(TOKEN_KEY, token);
      else sessionStorage.removeItem(TOKEN_KEY);
    } catch {
      // Storage blocked: the session just won't survive a reload.
    }
  },
};

let onUnauthorized: () => void = () => {};
export function setUnauthorizedHandler(handler: () => void) {
  onUnauthorized = handler;
}

// One refresh at a time: parallel 401s all wait on the same request.
let refreshing: Promise<boolean> | null = null;

/** Trade the HttpOnly refresh cookie for a new access token. False when the session is over. */
export function refreshSession(): Promise<boolean> {
  refreshing ??= fetch("/api/v1/auth/refresh", { method: "POST", credentials: "same-origin" })
    .then(async (res) => {
      if (!res.ok) return false;
      tokenStore.set((await res.json()).access_token);
      return true;
    })
    .catch(() => false)
    .finally(() => {
      refreshing = null;
    });
  return refreshing;
}

async function send(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<Response> {
  let payload: BodyInit | undefined;
  const baseHeaders: Record<string, string> = {};
  if (body instanceof FormData) {
    payload = body;
  } else if (body !== undefined) {
    baseHeaders["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  }

  const attempt = () => {
    const token = tokenStore.get();
    const headers = token ? { ...baseHeaders, Authorization: `Bearer ${token}` } : baseHeaders;
    return fetch(`/api/v1${path}`, { method, headers, body: payload, signal });
  };

  let res = await attempt();
  // Access tokens are short-lived; renew once and retry before treating this as signed out.
  if (res.status === 401 && tokenStore.get() && !path.startsWith("/auth/")) {
    if (await refreshSession()) res = await attempt();
    else onUnauthorized();
  }
  if (!res.ok) {
    const data = await res.json().catch(() => null);
    throw new ApiError(res.status, describeError(res.status, data));
  }
  return res;
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await send(method, path, body);
  return res.status === 204 || res.status === 202 ? (undefined as T) : res.json();
}

export type ChatEvent =
  | { event: "status"; data: { step: ChatStep; state: "active" | "done"; detail: string | null } }
  | { event: "user_message"; data: { id: string; content: string; redactions: number } }
  | { event: "token"; data: { text: string } }
  | {
      event: "done";
      data: { id: string; citations: Citation[]; suggestions: string[]; elapsed_ms: number };
    }
  | { event: "error"; data: { detail: string } };

export type DebugStep = "search" | "plan" | "analyze" | "quotes" | "claims";

export interface DebugDraft {
  summary: string;
  likely_causes: { cause: string; explanation: string }[];
}

export type DebugEvent =
  | { event: "run"; data: { run_id: string; question: string; redactions: number; mode?: DebugMode } }
  /** Waiting for a worker to start it. */
  | { event: "queued"; data: Record<string, never> }
  /** The agent wants to do something outside DevLens; the run is paused until someone decides. */
  | { event: "approval"; data: ActionRequest }
  /** How a proposed action ended: done (with the issue link), rejected, failed or skipped. */
  | { event: "action"; data: { action_id?: string; kind: string; status: string; result: Record<string, string> | null } }
  | { event: "agent_step"; data: AgentStep & { state: "active" | "done" } }
  | { event: "status"; data: { step: DebugStep; state: "active" | "done"; detail: string | null } }
  | { event: "draft"; data: DebugDraft }
  | { event: "done"; data: DebugResult & { elapsed_ms: number } }
  | { event: "error"; data: { detail: string } };

/** A personal access token for DevLens's MCP server. The token itself is shown only once. */
export interface ApiToken {
  id: string;
  name: string;
  prefix: string;
  created_at: string;
  expires_at: string | null;
  last_used_at: string | null;
}

export type ConnectorKind = "slack" | "github" | "jira" | "gdrive" | "code";

export interface Connector {
  id: string;
  kind: ConnectorKind;
  name: string;
  config: Record<string, unknown>;
  auto_sync: boolean;
  status: "idle" | "queued" | "syncing" | "ok" | "error";
  progress: string | null;
  last_error: string | null;
  last_synced_at: string | null;
  documents: number;
  secret_fields: string[];
  auth: "oauth" | "token" | "none";
  created_at: string;
}

export interface ConnectorKinds {
  kinds: Record<ConnectorKind, { label: string; secret_fields: string[] }>;
  code_roots: string[];
  /** Sources with a "Connect with…" button on this server. */
  oauth: Partial<Record<ConnectorKind, boolean>>;
  sync_minutes: number;
}

export interface OAuthGrant {
  provider: ConnectorKind;
  account: string;
  /** The config field the options fill in (channels, repo, cloud_id, folder). */
  field: string;
  multiple: boolean;
  options: { value: string; label: string; config?: Record<string, string> }[];
  install_url?: string;
}

export type Severity = "low" | "medium" | "high" | "critical";

export interface ActionItem {
  text: string;
  done: boolean;
}

export interface Postmortem {
  id: string;
  incident_id: string | null;
  title: string;
  severity: Severity | null;
  status: "draft" | "published";
  summary: string | null;
  impact: string | null;
  root_cause: string | null;
  resolution: string | null;
  lessons: string | null;
  action_items: ActionItem[];
  tags: string[];
  generation_status: "idle" | "running" | "done" | "error";
  created_by: string;
  created_at: string;
  updated_at: string;
  published_at: string | null;
}

export type PostmortemPatch = Partial<
  Pick<Postmortem, "title" | "severity" | "summary" | "impact" | "root_cause" | "resolution" | "lessons" | "action_items" | "tags">
>;

/** A past postmortem like a described problem: "Find a fix". */
export interface PostmortemMatch {
  id: string;
  title: string;
  severity: Severity | null;
  root_cause: string | null;
  resolution: string | null;
  action_items: ActionItem[];
  tags: string[];
  published_at: string | null;
  similarity: number;
  confidence: "strong" | "possible";
}

export type IssueSourceKind = "debug_run" | "chat_message" | "postmortem";

/** What an issue is filed from: a debug run (item = cause index), a chat answer, or a postmortem (item = action item). */
export interface IssueSource {
  kind: IssueSourceKind;
  id: string;
  /** -1 for the whole thing. */
  item: number;
}

export interface IssueLink {
  id: string;
  connector_id: string | null;
  source_kind: IssueSourceKind;
  source_id: string;
  item: number;
  provider: "github" | "jira";
  key: string;
  url: string;
  title: string;
  created_at: string;
}

export interface IssueTarget {
  connector_id: string;
  kind: "github" | "jira";
  name: string;
  where: string;
}

export interface JiraProject {
  key: string;
  name: string;
  issue_types: string[];
}

export type RunState = "queued" | "running" | "waiting" | "success" | "failure" | "cancelled" | "skipped";

export interface CiRun {
  id: number;
  workflow: string;
  title: string;
  state: RunState;
  event: string | null;
  branch: string | null;
  sha: string;
  actor: string | null;
  started_at: string | null;
  updated_at: string | null;
  duration_seconds: number | null;
  attempt: number;
  url: string | null;
}

export interface CiEnvironment {
  environment: string;
  state: "success" | "failure" | "error" | "in_progress" | "queued" | "pending" | "inactive";
  ref: string | null;
  sha: string;
  creator: string | null;
  created_at: string | null;
  updated_at: string | null;
  description: string | null;
  url: string | null;
  /** When the latest deploy didn't succeed: the one that's actually live. */
  live: { sha: string; ref: string | null; created_at: string | null } | null;
}

export interface CiStatus {
  connector_id: string;
  name: string;
  repo: string;
  fetched_at: string;
  runs: CiRun[];
  environments: CiEnvironment[];
  has_workflows?: boolean;
  errors: Partial<Record<"runs" | "deployments" | "connection", string>>;
}

export interface CodeFolders {
  /** The folder shown; null for the list of allowed roots. */
  path: string | null;
  parent: string | null;
  /** At a root, with several roots: "up" goes back to the list of them. */
  has_root_list?: boolean;
  is_git: boolean;
  folders: { name: string; path: string; git: boolean }[];
  truncated: boolean;
}

export interface SystemStatus {
  worker: boolean;
  /** Screenshots can be read only when the server's OCR engine is installed. */
  ocr?: boolean;
  /** Voice input (speech to text) and spoken answers (text to speech). */
  stt?: boolean;
  tts?: boolean;
  model: {
    name: string;
    remote: boolean;
    num_ctx: number;
    reachable: boolean;
    context_length: number | null;
    parameters: string | null;
  };
}

/** Where a fix pull request has got to (result.stage), as followed by the worker. */
export type FixStage =
  | "checks" | "checks_passed" | "checks_failed" | "no_checks" | "merge_blocked"
  | "merged" | "merged_no_runs" | "deployed" | "deploy_failed" | "closed" | "timed_out" | "stopped";

export interface FixRun { workflow: string; state: string; url: string; event?: string }
export interface FixFailure { workflow: string; workflow_file?: string; job?: string; step?: string; url?: string; tail: string }

export interface FixRequest {
  action_id: string;
  kind: "open_pr";
  /** drafting → pending (review) → approved → done (PR opened; see result.stage), or rejected / failed. */
  status: "drafting" | "pending" | "approved" | "done" | "rejected" | "failed" | "expired";
  created_at?: string | null;
  /** Proposing returned this answer's fix that's still in progress, instead of starting another. */
  existing?: boolean;
  payload: {
    target: { name: string; where: string };
    /** The answer it was proposed from. */
    source_kind?: "chat_message" | "debug_run";
    source_id?: string;
    title?: string;
    summary?: string;
    diff?: string;
    note?: string | null;
    base_branch?: string;
    files?: { path: string }[];
  };
  result: {
    reason?: string;
    detail?: string;
    stage?: FixStage;
    pr_number?: number;
    pr_url?: string;
    branch?: string;
    auto_merge?: boolean;
    runs?: FixRun[];
    deploy_runs?: FixRun[];
    failures?: FixFailure[];
    merged_by?: string;
    /** The fixed error showed up again in a CI log after the deploy. */
    regression?: { document_id: string; title: string; url: string | null; signature: string; seen_at: string };
  } | null;
}

export interface ActionRequest {
  action_id: string;
  run_id: string;
  kind: "create_issue";
  status: string;
  payload: {
    title: string;
    body: string;
    labels: string[];
    connector_id: string;
    target: { kind: string; name: string; where: string };
    jira_project: string | null;
  };
  result: Record<string, string> | null;
  expires_at: string | null;
}

export interface Learning {
  recurring: {
    times: number;
    latest_at: string;
    first_at: string;
    examples: string[];
    run_ids: string[];
    unanswered: number;
    best_run_id: string | null;
    postmortem: { id: string; title: string } | null;
  }[];
  regressions: {
    action_id: string;
    title: string | null;
    pr_number: number | null;
    pr_url: string | null;
    document_id: string;
    url: string | null;
    signature: string;
    seen_at: string;
  }[];
  gap_suggestions: { key: string; title: string; why: string; action: "connectors" | "import"; questions: number; examples: string[] }[];
}

/** The home page: each project's vitals, your work across projects, and setup progress. */
export interface HomeTask {
  id: string; title: string; status: TaskStatus; priority: "low" | "normal" | "high"; project_id: string; project: string;
  due_date: string | null; extension: boolean; overdue: boolean;
}
export interface Home {
  projects: {
    id: string; members: number; documents: number; connectors: number; open_incidents: number;
    my_open_tasks: number; unread_team: number; last_activity_at: string | null;
  }[];
  my_tasks: HomeTask[];
  to_review: HomeTask[];
  setup: { knowledge: boolean; connector: boolean; teammates: boolean; asked: boolean };
}

export interface AppNotification {
  id: string;
  project_id: string | null;
  kind: string;
  title: string;
  body: string | null;
  link: string | null;
  read: boolean;
  created_at: string | null;
}

export interface TeamChannel {
  id: string; name: string; topic: string | null; unread: number; last_read_at: string | null;
  /** A direct message is only for its two people; dm_with is the other one. */
  kind: "channel" | "dm"; dm_with: string | null;
  /** An incident's own room. */
  incident_id: string | null;
}
/** Someone in the project (only teammates see each other's email), or the DevLens agent. */
export interface TeamMember { id: string; name: string; email?: string; role?: Role; agent?: boolean }
export interface TeamFile { id: string; filename: string; content_type: string; size: number }
export interface TeamAction {
  type: "open_incident" | "update_incident" | "assign_task";
  params: Record<string, string | null>;
  summary: string;
  status: "pending" | "running" | "done" | "cancelled" | "failed";
  by?: string;
  result?: { text?: string; link?: string; incident_id?: string; task_id?: string };
}
export interface TeamMessage {
  id: string;
  channel_id: string;
  user_id: string | null;
  author: string;
  body: string;
  mentions: string[];
  action: TeamAction | null;
  reply_to: string | null;
  /** The message this one answers, in brief. */
  reply: { id: string; author: string; body: string } | null;
  attachments: TeamFile[];
  /** Emoji → who reacted. */
  reactions: Record<string, string[]>;
  deleted: boolean;
  /** A reply in this message's thread (the message that started it). */
  thread_id: string | null;
  reply_count: number;
  last_reply_at: string | null;
  thread_people: string[];
  created_at: string | null;
  edited_at: string | null;
}
export type TaskStatus = "open" | "in_progress" | "in_review" | "done" | "cancelled";
export type TaskActionKind =
  | "start" | "submit" | "approve" | "request_changes" | "complete" | "cancel" | "reopen"
  | "request_extension" | "approve_extension" | "decline_extension" | "comment";
export interface TeamTask {
  id: string;
  title: string;
  description: string | null;
  priority: "low" | "normal" | "high";
  status: TaskStatus;
  assignee_id: string | null;
  assignee: string | null;
  created_by: string | null;
  creator: string | null;
  due_date: string | null;
  /** The assignee asked for more time, not yet decided. */
  extension: { due_date: string; reason: string } | null;
  source_kind: string | null;
  source_id: string | null;
  created_at: string | null;
  updated_at: string | null;
  done_at: string | null;
  overdue: boolean;
  /** What you may do to it now ("edit" for changing it). Absent on live updates. */
  can?: (TaskActionKind | "edit")[];
}
export interface TaskEvent {
  id: string;
  user_id: string | null;
  who: string;
  kind: TaskActionKind | "created" | "edited" | "reassigned" | "due_changed";
  note: string | null;
  data: Record<string, string | null> | null;
  created_at: string | null;
}
export type TeamEvent =
  | { event: "message" | "message_updated"; data: TeamMessage }
  | { event: "channel"; data: TeamChannel }
  | { event: "task"; data: TeamTask };
export type LiveEvent =
  | { event: "ready"; data: Record<string, never> }
  | { event: "typing"; data: { channel_id: string; user_id: string; thread_id: string | null } }
  | { event: "notification"; data: AppNotification }
  | TeamEvent;

export interface PostmortemLink { id: string; title: string; status: string }

export interface RetrievalCheck {
  questions: number;
  recall: Record<string, number | null>;
  mrr: number | null;
  depth: number;
  results: { question_id: string; question: string; expected_document_id: string; rank: number | null }[];
}

/** A screenshot read by OCR and redacted. Nothing about it is stored on the server. */
export interface ScreenshotText {
  text: string;
  findings: Record<string, number>;
  /** A short version for a question: the stack trace in brief, or the end of the text. */
  context: string;
  trace: {
    language: string;
    exception: string | null;
    message: string | null;
    frames: { path: string; line: number | null; function: string | null; app: boolean }[];
  } | null;
  /** The image with redacted and unreadable text painted over, as a data URL. */
  masked_image: string;
  width: number;
  height: number;
  lines: number;
  unreadable: number;
}

/** Speech transcribed and redacted. The recording isn't stored. */
export interface Transcript {
  text: string;
  findings: Record<string, number>;
  language: string | null;
  duration_seconds: number;
}

// EventSource can't POST or send an Authorization header, so read the SSE stream by hand.
async function* streamEvents<E>(path: string, body: unknown, signal?: AbortSignal, method = "POST"): AsyncGenerator<E> {
  const res = await send(method, path, method === "GET" ? undefined : body, signal);
  const reader = res.body!.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += value;
    let end;
    while ((end = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      const event = block.match(/^event: (.*)$/m)?.[1];
      const data = block.match(/^data: (.*)$/m)?.[1];
      if (event && data) yield { event, data: JSON.parse(data) } as E;
    }
  }
}

function describeError(status: number, data: { detail?: unknown; fields?: string[] } | null): string {
  if (status === 422 && data?.fields?.length) return `Check these fields: ${data.fields.join(", ")}`;
  if (typeof data?.detail === "string") return data.detail;
  if (status === 429) return "Too many requests. Wait a minute and try again.";
  return `Request failed (${status})`;
}

interface TokenResponse {
  access_token: string;
}

export const api = {
  register: (email: string, password: string) =>
    request<TokenResponse>("POST", "/auth/register", { email, password }),
  login: (email: string, password: string) => request<TokenResponse>("POST", "/auth/login", { email, password }),
  me: () => request<User>("GET", "/auth/me"),
  authConfig: () => request<{ registration_open: boolean }>("GET", "/auth/config"),
  logout: () => fetch("/api/v1/auth/logout", { method: "POST", credentials: "same-origin" }).catch(() => {}),
  updateProfile: (display_name: string | null) => request<User>("PATCH", "/auth/me", { display_name }),
  setEmailNotifications: (on: boolean) => request<User>("PATCH", "/auth/me", { email_notifications: on }),
  setDailyDigest: (on: boolean) => request<User>("PATCH", "/auth/me", { daily_digest: on }),
  search: (q: string) => request<SearchHit[]>("GET", `/search?q=${encodeURIComponent(q)}`),
  activity: (params: { project_id?: string; action?: string; before?: string }) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v) as [string, string][]).toString();
    return request<{ items: AuditItem[]; more: boolean; actions: string[]; projects: { id: string; name: string }[] }>(
      "GET", `/activity${q ? `?${q}` : ""}`);
  },
  setOncall: (projectId: string, userId: string | null) =>
    request<{ user_id: string | null }>("PUT", `/projects/${projectId}/oncall`, { user_id: userId }),
  teamThread: (projectId: string, messageId: string) =>
    request<{ root: TeamMessage; items: TeamMessage[] }>("GET", `/projects/${projectId}/team/messages/${messageId}/thread`),
  openDm: (projectId: string, userId: string) => request<TeamChannel>("POST", `/projects/${projectId}/team/dm`, { user_id: userId }),
  teamTyping: (projectId: string, channelId: string, threadId?: string | null) =>
    request<void>("POST", `/projects/${projectId}/team/channels/${channelId}/typing`, { thread_id: threadId ?? null }),
  presence: (projectId: string) => request<string[]>("GET", `/projects/${projectId}/team/presence`),
  changePassword: (current_password: string, new_password: string) =>
    request<TokenResponse>("POST", "/auth/change-password", { current_password, new_password }),
  changeEmail: (new_email: string, password: string) =>
    request<void>("POST", "/auth/change-email", { new_email, password }),
  confirmEmail: (token: string) => request<User>("POST", "/auth/confirm-email", { token }),
  logoutAll: () => request<void>("POST", "/auth/logout-all"),
  myProjects: () => request<MyProject[]>("GET", "/auth/me/projects"),
  deleteAccount: (password: string) => request<void>("DELETE", "/auth/me", { password }),

  overview: (projectId: string, start: string, end: string) =>
    request<Overview>("GET", `/projects/${projectId}/overview?${query({ start, end })}`),
  digests: (projectId: string) => request<Digest[]>("GET", `/projects/${projectId}/digests`),
  digest: (projectId: string, id: string) => request<Digest>("GET", `/projects/${projectId}/digests/${id}`),
  previewDigest: (projectId: string) => request<Digest>("POST", `/projects/${projectId}/digests/preview`),
  setDigest: (projectId: string, enabled: boolean) =>
    request<{ subscribed: boolean }>("PUT", `/projects/${projectId}/digest-subscription`, { enabled }),

  incidents: (projectId: string, status?: "open" | "resolved") =>
    request<Incident[]>("GET", `/projects/${projectId}/incidents${status ? `?status=${status}` : ""}`),
  /** Open an incident from a debug run, chat answer, fix or CI run, or add it to an open one. */
  attachIncident: (projectId: string, body: {
    kind: IncidentSourceKind; ref_id: string; incident_id?: string; title?: string;
    severity?: Incident["severity"]; details?: Record<string, string | null | undefined>;
  }) => request<Incident>("POST", `/projects/${projectId}/incidents/attach`, body),
  incidentLinks: (projectId: string) =>
    request<Record<IncidentSourceKind, Record<string, { id: string; title: string; status: string }>>>(
      "GET", `/projects/${projectId}/incident-links`),
  incident: (projectId: string, id: string) =>
    request<Incident & { events: IncidentEvent[]; links?: { kind: string; ref_id: string }[]; resolve_hint?: string | null }>(
      "GET", `/projects/${projectId}/incidents/${id}`),
  createIncident: (projectId: string, title: string, document_ids: string[], severity: Incident["severity"]) =>
    request<Incident>("POST", `/projects/${projectId}/incidents`, { title, document_ids, severity }),
  updateIncident: (
    projectId: string,
    id: string,
    patch: Partial<Pick<Incident, "title" | "status" | "severity" | "summary">>,
  ) => request<Incident>("PATCH", `/projects/${projectId}/incidents/${id}`, patch),
  deleteIncident: (projectId: string, id: string) => request<void>("DELETE", `/projects/${projectId}/incidents/${id}`),
  regenerateIncident: (projectId: string, id: string, document_ids?: string[]) =>
    request<Incident>("POST", `/projects/${projectId}/incidents/${id}/regenerate`, { document_ids }),
  addIncidentEvent: (projectId: string, id: string, e: Pick<IncidentEvent, "time_text" | "actor" | "event_type" | "description">) =>
    request<IncidentEvent>("POST", `/projects/${projectId}/incidents/${id}/events`, e),
  editIncidentEvent: (
    projectId: string,
    id: string,
    eventId: string,
    e: Pick<IncidentEvent, "time_text" | "actor" | "event_type" | "description">,
  ) => request<IncidentEvent>("PATCH", `/projects/${projectId}/incidents/${id}/events/${eventId}`, e),
  deleteIncidentEvent: (projectId: string, id: string, eventId: string) =>
    request<void>("DELETE", `/projects/${projectId}/incidents/${id}/events/${eventId}`),
  reorderIncidentEvents: (projectId: string, id: string, event_ids: string[]) =>
    request<void>("POST", `/projects/${projectId}/incidents/${id}/events/reorder`, { event_ids }),
  postmortems: (projectId: string) => request<Postmortem[]>("GET", `/projects/${projectId}/postmortems`),
  postmortem: (projectId: string, id: string) => request<Postmortem>("GET", `/projects/${projectId}/postmortems/${id}`),
  createPostmortem: (projectId: string, body: { incident_id?: string; title?: string; severity?: Severity | null }) =>
    request<Postmortem>("POST", `/projects/${projectId}/postmortems`, body),
  updatePostmortem: (projectId: string, id: string, patch: PostmortemPatch) =>
    request<Postmortem>("PATCH", `/projects/${projectId}/postmortems/${id}`, patch),
  draftPostmortem: (projectId: string, id: string) =>
    request<Postmortem>("POST", `/projects/${projectId}/postmortems/${id}/draft`),
  publishPostmortem: (projectId: string, id: string) =>
    request<Postmortem>("POST", `/projects/${projectId}/postmortems/${id}/publish`),
  unpublishPostmortem: (projectId: string, id: string) =>
    request<Postmortem>("POST", `/projects/${projectId}/postmortems/${id}/unpublish`),
  deletePostmortem: (projectId: string, id: string) =>
    request<void>("DELETE", `/projects/${projectId}/postmortems/${id}`),
  findFix: (projectId: string, problem: string) =>
    request<PostmortemMatch[]>("POST", `/projects/${projectId}/postmortems/similar`, { problem }),
  postmortemMarkdown: async (projectId: string, id: string) =>
    (await send("GET", `/projects/${projectId}/postmortems/${id}/export.md`)).text(),
  incidentMarkdown: async (projectId: string, id: string) =>
    (await send("GET", `/projects/${projectId}/incidents/${id}/export.md`)).text(),
  forgotPassword: (email: string) => request<void>("POST", "/auth/forgot-password", { email }),
  resetPassword: (token: string, password: string) =>
    request<TokenResponse>("POST", "/auth/reset-password", { token, password }),

  listProjects: () => request<Project[]>("GET", "/projects"),
  createProject: (name: string) => request<Project>("POST", "/projects", { name }),
  renameProject: (projectId: string, name: string) => request<Project>("PATCH", `/projects/${projectId}`, { name }),
  deleteProject: (projectId: string) => request<void>("DELETE", `/projects/${projectId}`),
  listAudit: (projectId: string) => request<AuditEvent[]>("GET", `/projects/${projectId}/audit`),

  listMembers: (projectId: string) => request<Member[]>("GET", `/projects/${projectId}/members`),
  changeRole: (projectId: string, userId: string, role: Role) =>
    request<Member>("PATCH", `/projects/${projectId}/members/${userId}`, { role }),
  removeMember: (projectId: string, userId: string) =>
    request<void>("DELETE", `/projects/${projectId}/members/${userId}`),

  listInvites: (projectId: string) => request<Invite[]>("GET", `/projects/${projectId}/invites`),
  invite: (projectId: string, email: string, role: Role) =>
    request<Invite>("POST", `/projects/${projectId}/invites`, { email, role }),
  revokeInvite: (projectId: string, inviteId: string) =>
    request<void>("DELETE", `/projects/${projectId}/invites/${inviteId}`),
  previewInvite: (token: string) => request<InvitePreview>("GET", `/invites/${token}`),
  acceptInvite: (token: string) => request<{ project_id: string }>("POST", `/invites/${token}/accept`),

  listConversations: (projectId: string) =>
    request<Conversation[]>("GET", `/projects/${projectId}/conversations`),
  createConversation: (projectId: string) =>
    request<Conversation>("POST", `/projects/${projectId}/conversations`),
  getConversation: (projectId: string, conversationId: string) =>
    request<Conversation & { messages: ChatMessage[] }>(
      "GET",
      `/projects/${projectId}/conversations/${conversationId}`,
    ),
  deleteConversation: (projectId: string, conversationId: string) =>
    request<void>("DELETE", `/projects/${projectId}/conversations/${conversationId}`),
  rate: (projectId: string, targetType: "chat_message" | "debug_run", targetId: string, rating: -1 | 0 | 1,
    reason?: FeedbackReason, comment?: string) =>
    request<Feedback>("PUT", `/projects/${projectId}/feedback`, {
      target_type: targetType, target_id: targetId, rating, reason, comment,
    }),

  usage: (f: InsightFilters) => request<UsageInsights>("GET", `/insights/usage?${query(filterParams(f))}`),
  usageRequests: (f: InsightFilters, day?: string) =>
    request<UsageRequest[]>("GET", `/insights/usage/requests?${query({ ...filterParams(f), day })}`),
  usageCsv: async (f: InsightFilters) => (await send("GET", `/insights/usage/export.csv?${query(filterParams(f))}`)).blob(),
  quality: (f: InsightFilters) => request<QualityInsights>("GET", `/insights/quality?${query(filterParams(f))}`),
  models: () => request<{ default: string; chat: string[]; embedding: string[] }>("GET", "/insights/models"),
  prices: (projectId: string) => request<ModelPrice[]>("GET", `/projects/${projectId}/model-prices`),
  setPrices: (projectId: string, prices: Omit<ModelPrice, "used">[]) =>
    request<ModelPrice[]>("PUT", `/projects/${projectId}/model-prices`, prices),
  setBudget: (projectId: string, monthly_budget_usd: number | null, monthly_token_budget: number | null) =>
    request<unknown>("PATCH", `/projects/${projectId}/budget`, { monthly_budget_usd, monthly_token_budget }),

  evalQuestions: (projectId: string) => request<EvalQuestion[]>("GET", `/projects/${projectId}/eval/questions`),
  addEvalQuestion: (projectId: string, question: string, expected_keywords: string[], expected_document_id: string | null) =>
    request<EvalQuestion>("POST", `/projects/${projectId}/eval/questions`, {
      question, expected_keywords, expected_document_id,
    }),
  deleteEvalQuestion: (projectId: string, id: string) =>
    request<void>("DELETE", `/projects/${projectId}/eval/questions/${id}`),
  evalRuns: (projectId: string) => request<EvalRun[]>("GET", `/projects/${projectId}/eval/runs`),
  startEvalRun: (projectId: string, model: string) =>
    request<EvalRun>("POST", `/projects/${projectId}/eval/runs`, { model }),
  /** Where search ranks each question's expected document (recall@k, MRR); no model call. */
  retrievalCheck: (projectId: string) => request<RetrievalCheck>("GET", `/projects/${projectId}/eval/retrieval`),
  evalRun: (projectId: string, runId: string) =>
    request<EvalRun & { results: EvalResult[] }>("GET", `/projects/${projectId}/eval/runs/${runId}`),

  sendMessage: (projectId: string, conversationId: string, content: string, signal?: AbortSignal) =>
    streamEvents<ChatEvent>(`/projects/${projectId}/conversations/${conversationId}/messages`, { content }, signal),
  regenerate: (projectId: string, conversationId: string, signal?: AbortSignal) =>
    streamEvents<ChatEvent>(`/projects/${projectId}/conversations/${conversationId}/regenerate`, undefined, signal),

  listDocuments: (projectId: string) => request<DocumentSummary[]>("GET", `/projects/${projectId}/documents`),
  deleteDocument: (projectId: string, documentId: string) =>
    request<void>("DELETE", `/projects/${projectId}/documents/${documentId}`),

  uploadImport: (projectId: string, file: File, title: string, sourceType: string) => {
    const form = new FormData();
    form.append("file", file);
    if (title) form.append("title", title);
    if (sourceType) form.append("source_type", sourceType);
    return request<ImportPreview>("POST", `/projects/${projectId}/imports`, form);
  },
  listImports: (projectId: string) => request<ImportPreview[]>("GET", `/projects/${projectId}/imports`),
  confirmImport: (projectId: string, importId: string) =>
    request<{ document_id: string; chunk_count: number }>("POST", `/projects/${projectId}/imports/${importId}/confirm`),
  discardImport: (projectId: string, importId: string) =>
    request<void>("DELETE", `/projects/${projectId}/imports/${importId}`),

  readScreenshot: (projectId: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<ScreenshotText>("POST", `/projects/${projectId}/media/ocr`, form);
  },

  /** `partial`: a live preview of a recording still in progress (not audited; silence isn't an error). */
  transcribe: (projectId: string, recording: Blob, filename: string, partial = false) => {
    const form = new FormData();
    form.append("file", recording, filename);
    return request<Transcript>("POST", `/projects/${projectId}/media/transcribe${partial ? "?partial=true" : ""}`, form);
  },
  /** WAV audio of a piece of an answer, or null when there's nothing worth saying. */
  speech: async (projectId: string, text: string, signal?: AbortSignal): Promise<Blob | null> => {
    const res = await send("POST", `/projects/${projectId}/speech`, { text }, signal);
    return res.status === 204 ? null : res.blob();
  },

  /** Re-attach to a run: every event from the start, then live ones, until it ends. */
  debugRunEvents: (projectId: string, runId: string, signal?: AbortSignal) =>
    streamEvents<DebugEvent>(`/projects/${projectId}/debug-runs/${runId}/events`, undefined, signal, "GET"),
  debugStream: (projectId: string, question: string, signal?: AbortSignal, mode: DebugMode = "quick", proposeIssue = false) =>
    streamEvents<DebugEvent>(`/projects/${projectId}/debug/stream`, { question, mode, propose_issue: proposeIssue }, signal),
  approveAction: (projectId: string, actionId: string, edits: { title?: string; body?: string; jira_project?: string }) =>
    request<ActionRequest>("POST", `/projects/${projectId}/actions/${actionId}/approve`, edits),
  proposeFix: (projectId: string, source: { kind: "chat_message" | "debug_run"; id: string }) =>
    request<FixRequest>("POST", `/projects/${projectId}/fixes`, { source_kind: source.kind, source_id: source.id }),
  /** Draft a postmortem from a verified analysis or a fix (no model call), or get the one it has. */
  postmortemFrom: (projectId: string, source: { kind: "debug_run" | "fix"; id: string }) =>
    request<{ id: string; title: string; status: string; new: boolean }>(
      "POST", `/projects/${projectId}/${source.kind === "fix" ? "fixes" : "debug-runs"}/${source.id}/postmortem`),
  postmortemLinks: (projectId: string) =>
    request<{ debug_runs: Record<string, PostmortemLink>; fixes: Record<string, PostmortemLink> }>(
      "GET", `/projects/${projectId}/postmortem-links`),
  teamMembers: (projectId: string) => request<TeamMember[]>("GET", `/projects/${projectId}/team/members`),
  teamChannels: (projectId: string) => request<TeamChannel[]>("GET", `/projects/${projectId}/team/channels`),
  createTeamChannel: (projectId: string, name: string, topic?: string) =>
    request<TeamChannel>("POST", `/projects/${projectId}/team/channels`, { name, topic }),
  /** A page of messages, oldest first; `more` means there are older ones (pass the oldest id as before). */
  teamMessages: (projectId: string, channelId: string, before?: string) =>
    request<{ items: TeamMessage[]; more: boolean }>(
      "GET", `/projects/${projectId}/team/channels/${channelId}/messages${before ? `?before=${before}` : ""}`),
  postTeamMessage: (projectId: string, channelId: string,
                    body: { body: string; mentions: string[]; reply_to?: string | null; attachment_ids?: string[]; thread_id?: string | null }) =>
    request<TeamMessage>("POST", `/projects/${projectId}/team/channels/${channelId}/messages`, body),
  editTeamMessage: (projectId: string, messageId: string, body: string) =>
    request<TeamMessage>("PATCH", `/projects/${projectId}/team/messages/${messageId}`, { body }),
  deleteTeamMessage: (projectId: string, messageId: string) =>
    request<TeamMessage>("DELETE", `/projects/${projectId}/team/messages/${messageId}`),
  reactTeamMessage: (projectId: string, messageId: string, emoji: string) =>
    request<TeamMessage>("POST", `/projects/${projectId}/team/messages/${messageId}/reactions`, { emoji }),
  /** Upload a file to send with your next message. */
  uploadTeamFile: (projectId: string, channelId: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<TeamFile>("POST", `/projects/${projectId}/team/channels/${channelId}/attachments`, form);
  },
  /** A shared file's bytes (it needs your sign-in, so it can't be a plain link). */
  teamFile: async (projectId: string, fileId: string) =>
    (await send("GET", `/projects/${projectId}/team/attachments/${fileId}`)).blob(),
  readTeamChannel: (projectId: string, channelId: string) =>
    request<void>("POST", `/projects/${projectId}/team/channels/${channelId}/read`),
  decideTeamAction: (projectId: string, messageId: string, confirm: boolean) =>
    request<TeamMessage>("POST", `/projects/${projectId}/team/messages/${messageId}/action`, { confirm }),
  tasks: (projectId: string, scope: "mine" | "review" | "created" | "all", closed = false) =>
    request<{ items: TeamTask[]; counts: { mine: number; review: number } }>(
      "GET", `/projects/${projectId}/tasks?scope=${scope}&closed=${closed}`),
  /** Open tasks per person, numbers only. */
  taskLoad: (projectId: string) => request<Record<string, number>>("GET", `/projects/${projectId}/tasks-load`),
  task: (projectId: string, taskId: string) =>
    request<TeamTask & { events: TaskEvent[] }>("GET", `/projects/${projectId}/tasks/${taskId}`),
  createTask: (projectId: string, body: {
    title: string; description?: string | null; assignee_id?: string | null; due_date?: string | null;
    priority?: TeamTask["priority"]; source_kind?: string; source_id?: string;
  }) => request<TeamTask>("POST", `/projects/${projectId}/tasks`, body),
  updateTask: (projectId: string, taskId: string, body: {
    title?: string; description?: string; priority?: TeamTask["priority"]; assignee_id?: string;
    due_date?: string | null; clear_due?: boolean;
  }) => request<TeamTask>("PATCH", `/projects/${projectId}/tasks/${taskId}`, body),
  taskAction: (projectId: string, taskId: string, action: TaskActionKind, note?: string, due_date?: string) =>
    request<TeamTask>("POST", `/projects/${projectId}/tasks/${taskId}/actions`, { action, note: note || null, due_date: due_date || null }),
  home: () => request<Home>("GET", "/home"),
  notifications: (unread = false) =>
    request<{ unread: number; items: AppNotification[] }>("GET", `/notifications${unread ? "?unread=true" : ""}`),
  readNotification: (id: string) => request<void>("POST", `/notifications/${id}/read`),
  readAllNotifications: () => request<void>("POST", "/notifications/read-all"),
  /** The tab's one live stream: your notifications, and the team events of projectId if given. Use live.ts. */
  liveStream: (projectId: string | null, signal?: AbortSignal) =>
    streamEvents<LiveEvent>(`/notifications/stream${projectId ? `?project_id=${projectId}` : ""}`, undefined, signal, "GET"),
  /** Recurring problems, regressed fixes and what to add next (no model calls). */
  learning: (projectId: string) => request<Learning>("GET", `/projects/${projectId}/learning`),
  /** The project's fix pull requests, newest first. */
  fixes: (projectId: string) => request<FixRequest[]>("GET", `/projects/${projectId}/actions?kind=open_pr`),
  fixStatus: (projectId: string, actionId: string) => request<FixRequest>("GET", `/projects/${projectId}/actions/${actionId}`),
  approveFix: (projectId: string, actionId: string, edits: { title?: string; auto_merge: boolean }) =>
    request<FixRequest>("POST", `/projects/${projectId}/actions/${actionId}/approve`, edits),
  rejectAction: (projectId: string, actionId: string) =>
    request<ActionRequest>("POST", `/projects/${projectId}/actions/${actionId}/reject`),

  setMcp: (projectId: string, enabled: boolean) =>
    request<{ enabled: boolean }>("PUT", `/projects/${projectId}/mcp`, { enabled }),
  listTokens: () => request<ApiToken[]>("GET", "/auth/tokens"),
  createToken: (name: string, expires_in_days: 30 | 90 | 365 | null) =>
    request<ApiToken & { token: string }>("POST", "/auth/tokens", { name, expires_in_days }),
  revokeToken: (id: string) => request<void>("DELETE", `/auth/tokens/${id}`),

  systemStatus: () => request<SystemStatus>("GET", "/system/status"),

  connectorKinds: (projectId: string) => request<ConnectorKinds>("GET", `/projects/${projectId}/connector-kinds`),
  connectors: (projectId: string) => request<Connector[]>("GET", `/projects/${projectId}/connectors`),
  issueTargets: (projectId: string) => request<IssueTarget[]>("GET", `/projects/${projectId}/issue-targets`),
  jiraProjects: (projectId: string, connectorId: string) =>
    request<JiraProject[]>("GET", `/projects/${projectId}/issue-targets/${connectorId}/jira-projects`),
  draftIssue: (projectId: string, source: IssueSource) =>
    request<{ title: string; body: string; existing: IssueLink[] }>("POST", `/projects/${projectId}/issues/draft`, {
      source_kind: source.kind,
      source_id: source.id,
      item: source.item,
    }),
  createIssue: (
    projectId: string,
    source: IssueSource,
    issue: {
      connector_id: string;
      title: string;
      body: string;
      labels: string[];
      jira_project?: string;
      jira_issue_type?: string;
      allow_duplicate?: boolean;
    },
  ) =>
    request<IssueLink>("POST", `/projects/${projectId}/issues`, {
      source_kind: source.kind,
      source_id: source.id,
      item: source.item,
      ...issue,
    }),
  issueLinks: (projectId: string, kind: IssueSourceKind, id: string) =>
    request<IssueLink[]>("GET", `/projects/${projectId}/issues?source_kind=${kind}&source_id=${encodeURIComponent(id)}`),
  ci: (projectId: string) => request<CiStatus[]>("GET", `/projects/${projectId}/ci`),
  codeFolders: (projectId: string, path?: string | null) =>
    request<CodeFolders>(
      "GET",
      `/projects/${projectId}/code-folders${path ? `?path=${encodeURIComponent(path)}` : ""}`,
    ),
  createConnector: (
    projectId: string,
    body: {
      kind: ConnectorKind;
      name: string;
      config: Record<string, unknown>;
      secret: Record<string, string>;
      auto_sync: boolean;
      grant_id?: string;
    },
  ) => request<Connector>("POST", `/projects/${projectId}/connectors`, body),
  updateConnector: (
    projectId: string,
    id: string,
    patch: {
      name?: string;
      config?: Record<string, unknown>;
      secret?: Record<string, string>;
      auto_sync?: boolean;
      grant_id?: string;
    },
  ) => request<Connector>("PATCH", `/projects/${projectId}/connectors/${id}`, patch),
  testConnector: (projectId: string, id: string) =>
    request<{ message: string }>("POST", `/projects/${projectId}/connectors/${id}/test`),
  syncConnector: (projectId: string, id: string) =>
    request<Connector>("POST", `/projects/${projectId}/connectors/${id}/sync`),
  disconnectConnector: (projectId: string, id: string) =>
    request<{ connector: Connector; message: string }>("POST", `/projects/${projectId}/connectors/${id}/disconnect`),
  deleteConnector: (projectId: string, id: string) =>
    request<void>("DELETE", `/projects/${projectId}/connectors/${id}`),
  oauthStart: (projectId: string, provider: ConnectorKind) =>
    request<{ url: string }>("POST", `/projects/${projectId}/oauth/${provider}/start`),
  oauthGrant: (projectId: string, grantId: string) =>
    request<OAuthGrant>("GET", `/projects/${projectId}/oauth/grants/${grantId}`),
  listRuns: (projectId: string) => request<DebugRun[]>("GET", `/projects/${projectId}/debug-runs`),
  deleteRun: (projectId: string, runId: string) =>
    request<void>("DELETE", `/projects/${projectId}/debug-runs/${runId}`),
  /** Carry on a failed run from its last checkpoint; follow it with debugRunEvents. */
  resumeRun: (projectId: string, runId: string) =>
    request<DebugResult>("POST", `/projects/${projectId}/debug-runs/${runId}/resume`),
};
