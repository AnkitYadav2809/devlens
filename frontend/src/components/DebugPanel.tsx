import { Bot, CheckCircle2, Circle, History, Loader2, PenLine, RotateCcw, Search, ShieldCheck, Zap } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";

import {
  api,
  atLeast,
  type ActionRequest,
  type DebugDraft,
  type DebugEvent,
  type DebugMode,
  type DebugResult,
  type DebugStep,
  type DocumentSummary,
  type PostmortemMatch,
  type Role,
} from "../api";
import AgentSteps, { type LiveStep } from "./AgentSteps";
import { MatchList } from "./PostmortemsPanel";
import Redacted from "./Redacted";
import Report from "./Report";
import { ApprovalCard, type ActionOutcome } from "./ApprovalCard";
import { useScreenshotAttach } from "./ScreenshotAttach";
import { useVoiceInput } from "./Voice";
import { Alert } from "./ui";

const LONG_QUESTION_CHARS = 1500;

type Step = DebugStep | "privacy";
type StepState = { state: "active" | "done"; detail: string | null };

type StepDef = { key: Step; label: string; hint?: string };

const PRIVACY: StepDef = { key: "privacy", label: "Redacting secrets and personal data" };
const CHECKS: StepDef[] = [
  { key: "analyze", label: "Analyzing the evidence", hint: "the answer starts streaming once the model has read it" },
  { key: "quotes", label: "Checking every quote against its source" },
  { key: "claims", label: "Checking each cause is backed by its evidence" },
];
const QUICK_STEPS: StepDef[] = [PRIVACY, { key: "search", label: "Searching chats, docs, issues and code" }, ...CHECKS];

const MODES: { key: DebugMode; label: string; icon: typeof Zap; hint: string }[] = [
  { key: "quick", label: "Quick analysis", icon: Zap, hint: "One search, then the analysis." },
  {
    key: "investigate",
    label: "Investigate",
    icon: Bot,
    hint: "An agent decides what to look at (code, commits, CI/CD, incidents, past postmortems) before the analysis. Slower: several minutes on a local model.",
  },
];
const MODE_KEY = "devlens.debugMode";

function StepRow({ def, s }: { def: StepDef; s?: StepState }) {
  const state = s?.state ?? "pending";
  const Icon = state === "done" ? CheckCircle2 : state === "active" ? Loader2 : Circle;
  const detail = s?.detail ?? (state === "active" ? def.hint : null);
  return (
    <div className={`step ${state}`}>
      <Icon size={15} className={state === "active" ? "spin" : undefined} />
      <span>
        {def.label}
        {detail && <span className="detail"> · {detail}</span>}
      </span>
    </div>
  );
}

function StepList({
  steps,
  mode,
  agentSteps,
}: {
  steps: Partial<Record<Step, StepState>>;
  mode: DebugMode;
  agentSteps: LiveStep[];
}) {
  if (mode === "quick")
    return (
      <div className="steps" aria-live="polite">
        {QUICK_STEPS.map((def) => (
          <StepRow key={def.key} def={def} s={steps[def.key]} />
        ))}
      </div>
    );
  const planning = steps.plan;
  const gathered = steps.search?.state === "done";
  return (
    <div className="steps" aria-live="polite">
      <StepRow def={PRIVACY} s={steps.privacy} />
      {agentSteps.length > 0 && <AgentSteps steps={agentSteps} />}
      {planning && !gathered && (
        <StepRow def={{ key: "plan", label: "Deciding what to look at next", hint: "the model picks the next tool" }} s={planning} />
      )}
      <StepRow def={{ key: "search", label: "Gathering what it found" }} s={steps.search} />
      {CHECKS.map((def) => (
        <StepRow key={def.key} def={def} s={steps[def.key]} />
      ))}
    </div>
  );
}

function Draft({ draft }: { draft: DebugDraft }) {
  return (
    <div className="report draft" aria-live="polite">
      <p className="status-line">
        <PenLine size={16} /> Draft: still being written, nothing here is verified yet
      </p>
      {draft.summary && (
        <p>
          <Redacted text={draft.summary} />
        </p>
      )}
      {draft.likely_causes.map((c, i) => (
        <article key={i} className="cause">
          <header>
            <strong className="grow">
              <Redacted text={c.cause} />
            </strong>
          </header>
          {c.explanation && (
            <p className="muted">
              <Redacted text={c.explanation} />
            </p>
          )}
        </article>
      ))}
    </div>
  );
}

export default function DebugPanel({ projectId, role }: { projectId: string; role: Role }) {
  const [question, setQuestion] = useState("");
  const [documents, setDocuments] = useState<DocumentSummary[] | null>(null);
  const [steps, setSteps] = useState<Partial<Record<Step, StepState>> | null>(null);
  const [draft, setDraft] = useState<DebugDraft | null>(null);
  const [result, setResult] = useState<DebugResult | null>(null);
  const [elapsed, setElapsed] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [mode, setMode] = useState<DebugMode>(() => {
    try {
      return localStorage.getItem(MODE_KEY) === "investigate" ? "investigate" : "quick";
    } catch {
      return "quick";
    }
  });
  // The mode of the run on screen, which the switch can change under it.
  const [runMode, setRunMode] = useState<DebugMode>(mode);
  const [agentSteps, setAgentSteps] = useState<LiveStep[]>([]);
  // Past postmortems like this bug: back in about a second, long before the analysis.
  const [seenBefore, setSeenBefore] = useState<PostmortemMatch[] | null>(null);
  const abort = useRef<AbortController | null>(null);
  // Waiting for a worker to pick the run up.
  const [queued, setQueued] = useState(false);
  // Investigate: propose filing the report as an issue when done, for a person to approve.
  const [proposeIssue, setProposeIssue] = useState(false);
  const [approval, setApproval] = useState<ActionRequest | null>(null);
  // Where an issue could be filed; null until known. Without any, the option is unavailable.
  const [issueTargets, setIssueTargets] = useState<number | null>(null);
  const [outcome, setOutcome] = useState<ActionOutcome | null>(null);
  // The run that just failed on screen, so it can be resumed from where it stopped.
  const [failedRun, setFailedRun] = useState<string | null>(null);
  const [searchParams, setSearchParams] = useSearchParams();
  // The run on screen, kept for this tab so a reload picks it up again.
  const runKey = `devlens.debugRun.${projectId}`;
  const remember = (id: string) => {
    try {
      sessionStorage.setItem(runKey, id);
    } catch {
      /* only a convenience */
    }
  };
  const forget = () => {
    try {
      sessionStorage.removeItem(runKey);
    } catch {
      /* only a convenience */
    }
  };
  const screenshot = useScreenshotAttach(
    projectId,
    (text) => setQuestion((q) => (q.trim() ? `${q.trimEnd()}\n\n${text}` : text)),
    busy,
  );
  const voice = useVoiceInput(projectId, {
    onSend: (text) => {
      const q = question.trim() ? `${question.trimEnd()} ${text}` : text;
      setQuestion(q);
      analyze(q);
    },
    onUse: (text) => setQuestion((q) => (q.trim() ? `${q.trimEnd()} ${text}` : text)),
    sendLabel: mode === "investigate" ? "Investigate" : "Analyze",
    disabled: busy,
  });

  useEffect(() => {
    api.listDocuments(projectId).then(setDocuments, () => setDocuments([]));
  }, [projectId]);

  // Leaving the page stops listening; the analysis itself finishes on the server.
  useEffect(() => {
    if (mode !== "investigate" || issueTargets !== null || !atLeast(role, "member")) return;
    api.issueTargets(projectId).then((t) => setIssueTargets(t.length), () => setIssueTargets(null));
  }, [mode, projectId, role, issueTargets]);

  useEffect(() => () => abort.current?.abort(), []);

  // Pick up a run already going: one opened from Debug history (?run=), or the one this tab was
  // showing before a reload. It kept running on the server either way.
  useEffect(() => {
    let id = searchParams.get("run");
    if (id) setSearchParams({}, { replace: true });
    else {
      try {
        id = sessionStorage.getItem(runKey);
      } catch {
        id = null;
      }
    }
    if (id) {
      const runId = id;
      follow((signal) => api.debugRunEvents(projectId, runId, signal), "quick", true);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    analyze(question);
  };

  async function analyze(question: string) {
    if (!question.trim()) return;
    if (question.trim().length >= 10)
      api.findFix(projectId, question.trim()).then(setSeenBefore, () => setSeenBefore(null));
    await follow((signal) => api.debugStream(projectId, question, signal, mode, mode === "investigate" && proposeIssue && issueTargets !== 0), mode);
  }

  /** Carry on the failed run from its last checkpoint: the work already done isn't repeated. */
  async function resume(runId: string) {
    try {
      await api.resumeRun(projectId, runId);
    } catch (err) {
      setFailedRun(null);
      setError((err as Error).message);
      return;
    }
    await follow((signal) => api.debugRunEvents(projectId, runId, signal), runMode, true);
  }

  /** Show a run's progress: a new one, or one already going (after a reload, or from history). */
  async function follow(open: (signal: AbortSignal) => AsyncGenerator<DebugEvent>, runMode: DebugMode, resumed = false) {
    abort.current?.abort();
    const controller = new AbortController();
    abort.current = controller;
    setError(null);
    setResult(null);
    setDraft(null);
    setElapsed(null);
    setSteps({ privacy: { state: "active", detail: null } });
    setAgentSteps([]);
    setRunMode(runMode);
    setBusy(true);
    setQueued(false);
    setApproval(null);
    setOutcome(null);
    setFailedRun(null);
    if (!resumed) setSeenBefore(null);
    let runId: string | null = null;
    try {
      for await (const ev of open(controller.signal)) {
        if (ev.event === "run") {
          runId = ev.data.run_id;
          remember(runId);
          if (resumed) {
            setQuestion(ev.data.question);
            if (ev.data.mode) setRunMode(ev.data.mode);
          }
          const n = ev.data.redactions;
          setSteps({
            privacy: {
              state: "done",
              detail: resumed ? "Picked up where it was" : n ? `${n} item${n === 1 ? "" : "s"} redacted` : "Nothing to redact",
            },
          });
        } else if (ev.event === "queued") {
          setQueued(true);
        } else if (ev.event === "status") {
          setQueued(false);
          const { step, state, detail } = ev.data;
          setSteps((s) => {
            const next = { ...s, [step]: { state, detail } };
            // A widened search starts the analysis over (quick mode only).
            if (step === "search" && state === "active") {
              delete next.analyze;
              delete next.quotes;
              delete next.claims;
              setDraft(null);
            }
            return next;
          });
        } else if (ev.event === "agent_step") {
          setQueued(false);
          const step = ev.data;
          setAgentSteps((list) => [...list.filter((x) => x.n !== step.n), step].sort((a, b) => a.n - b.n));
        } else if (ev.event === "approval") {
          // The run is paused for a decision; the stream stays open and carries the outcome.
          setApproval(ev.data);
          setDraft(null);
        } else if (ev.event === "action") {
          setOutcome(ev.data);
        } else if (ev.event === "draft") {
          setDraft(ev.data);
        } else if (ev.event === "done") {
          setResult(ev.data);
          // The model call failed (a timeout, say): the run can carry on from that step.
          if (ev.data.status === "error") setFailedRun(runId);
          setElapsed(resumed ? null : ev.data.elapsed_ms);
          setDraft(null);
          forget();
        } else if (ev.event === "error") {
          setError(ev.data.detail);
          setFailedRun(runId);
          forget();
        }
      }
    } catch (err) {
      if ((err as Error).name !== "AbortError") setError((err as Error).message);
    } finally {
      setBusy(false);
      setQueued(false);
    }
  }


  return (
    <div className="stack">
      {documents?.length === 0 && (
        <Alert kind="notice">
          This project has no knowledge yet.{" "}
          {atLeast(role, "member") ? (
            <>
              <Link to="../import">Import a chat or log</Link> or <Link to="../connectors">connect a source</Link> first.
            </>
          ) : (
            "Ask a member or admin to import chats or connect sources."
          )}
        </Alert>
      )}
      <form onSubmit={submit} className="card stack">
        <label>
          Describe the bug
          <textarea
            rows={5}
            required
            maxLength={10000}
            placeholder="e.g. Checkout returns 500 errors since this afternoon's deploy. What's the likely cause? You can paste a screenshot of the error too."
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            onPaste={screenshot.onPaste}
            onDrop={screenshot.onDrop}
            onDragOver={screenshot.onDragOver}
          />
        </label>
        {screenshot.review}
        {voice.panel}
        {question.length > LONG_QUESTION_CHARS && (
          <Alert kind="notice">
            Long questions crowd out evidence and are slow on local models. Keep the question short and import logs or
            chats instead, so they're searched and can be cited.
          </Alert>
        )}
        <div className="debug-mode">
          <div className="segmented" role="group" aria-label="How to analyze">
            {MODES.map(({ key, label, icon: Icon }) => (
              <button
                key={key}
                type="button"
                className={mode === key ? "on" : ""}
                aria-pressed={mode === key}
                disabled={busy}
                onClick={() => {
                  setMode(key);
                  try {
                    localStorage.setItem(MODE_KEY, key);
                  } catch {
                    /* only a convenience */
                  }
                }}
              >
                <Icon size={14} /> {label}
              </button>
            ))}
          </div>
          <p className="hint">{MODES.find((m) => m.key === mode)!.hint}</p>

        </div>
        {mode === "investigate" && atLeast(role, "member") && (
          <label className={`option-toggle ${proposeIssue ? "on" : ""} ${issueTargets === 0 ? "unavailable" : ""}`}>
            <input
              type="checkbox"
              role="switch"
              checked={proposeIssue && issueTargets !== 0}
              disabled={busy || issueTargets === 0}
              onChange={(e) => setProposeIssue(e.target.checked)}
            />
            <span className="option-switch" aria-hidden="true" />
            <span className="option-text">
              <span className="option-title">
                <ShieldCheck size={15} /> Draft an issue when done
              </span>
              <span className="hint">
                {issueTargets === 0 ? (
                  <>
                    Needs a GitHub repository or Jira site: <Link to="../connectors">connect one</Link>.
                  </>
                ) : (
                  "If the report is verified, the agent drafts a GitHub or Jira issue and waits. Nothing is filed until a member approves it."
                )}
              </span>
            </span>
          </label>
        )}
        <div className="row spread">
          <p className="hint">Secrets and personal data are redacted before your question reaches the model.</p>
          <div className="row" style={{ gap: "0.5rem" }}>
            {screenshot.button}
            {voice.button}
            <button type="submit" disabled={busy || !question.trim()}>
              {busy ? <Loader2 size={16} className="spin" /> : mode === "investigate" ? <Bot size={16} /> : <Search size={16} />}
              {busy ? (runMode === "investigate" ? "Investigating…" : "Analyzing…") : mode === "investigate" ? "Investigate" : "Analyze"}
            </button>
          </div>
        </div>
      </form>
      {seenBefore && seenBefore.length > 0 && (
        <section className="card stack seen-before">
          <div className="row" style={{ gap: "0.5rem" }}>
            <History size={17} />
            <div className="grow">
              <h2>Seen before</h2>
              <p className="hint">
                Published postmortems describe a similar problem. Check their fix while the analysis runs.
              </p>
            </div>
          </div>
          <MatchList projectId={projectId} matches={seenBefore} />
        </section>
      )}
      {queued && (
        <p className="hint row" style={{ gap: "0.4rem" }}>
          <Loader2 size={14} className="spin" /> Waiting for the background worker to start the analysis…
        </p>
      )}
      {steps && (busy || !result) && <StepList steps={steps} mode={runMode} agentSteps={agentSteps} />}
      {busy && (
        <p className="hint">
          You can leave this page: the analysis keeps running and lands in <Link to="../history">Debug history</Link>.
        </p>
      )}
      {draft && <Draft draft={draft} />}
      {(approval || outcome) && (
        <ApprovalCard
          key={approval?.action_id ?? "outcome"}
          projectId={projectId}
          request={approval ?? ({ payload: { target: {} } } as ActionRequest)}
          role={role}
          outcome={outcome}
        />
      )}
      {error && <Alert kind="error">{error}</Alert>}
      {failedRun && !busy && (
        <div className="row">
          <button className="secondary" onClick={() => resume(failedRun)}>
            <RotateCcw size={14} /> Resume from where it stopped
          </button>
          <span className="muted small">Keeps the evidence it already found; only the failed step runs again.</span>
        </div>
      )}
      {result && (
        <>
          {elapsed !== null && <p className="hint">Finished in {Math.round(elapsed / 1000)} s.</p>}
          <Report result={result} documents={documents ?? []} projectId={projectId} role={role} />
        </>
      )}
    </div>
  );
}
