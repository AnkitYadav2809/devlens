import { CheckCircle2, Circle, History, Loader2, PenLine, Search } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";

import {
  api,
  atLeast,
  type DebugDraft,
  type DebugResult,
  type DebugStep,
  type DocumentSummary,
  type PostmortemMatch,
  type Role,
} from "../api";
import { MatchList } from "./PostmortemsPanel";
import Redacted from "./Redacted";
import Report from "./Report";
import { Alert } from "./ui";

const LONG_QUESTION_CHARS = 1500;

type Step = DebugStep | "privacy";
type StepState = { state: "active" | "done"; detail: string | null };

const STEPS: { key: Step; label: string; hint?: string }[] = [
  { key: "privacy", label: "Redacting secrets and personal data" },
  { key: "search", label: "Searching chats, docs, issues and code" },
  { key: "analyze", label: "Analyzing the evidence", hint: "the answer starts streaming once the model has read it" },
  { key: "quotes", label: "Checking every quote against its source" },
  { key: "claims", label: "Checking each cause is backed by its evidence" },
];

function StepList({ steps }: { steps: Partial<Record<Step, StepState>> }) {
  return (
    <div className="steps" aria-live="polite">
      {STEPS.map(({ key, label, hint }) => {
        const s = steps[key];
        const state = s?.state ?? "pending";
        const Icon = state === "done" ? CheckCircle2 : state === "active" ? Loader2 : Circle;
        const detail = s?.detail ?? (state === "active" ? hint : null);
        return (
          <div key={key} className={`step ${state}`}>
            <Icon size={15} className={state === "active" ? "spin" : undefined} />
            <span>
              {label}
              {detail && <span className="detail"> · {detail}</span>}
            </span>
          </div>
        );
      })}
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
  // Past postmortems like this bug: back in about a second, long before the analysis.
  const [seenBefore, setSeenBefore] = useState<PostmortemMatch[] | null>(null);
  const abort = useRef<AbortController | null>(null);

  useEffect(() => {
    api.listDocuments(projectId).then(setDocuments, () => setDocuments([]));
  }, [projectId]);

  // Leaving the page stops listening; the analysis itself finishes on the server.
  useEffect(() => () => abort.current?.abort(), []);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    abort.current?.abort();
    const controller = new AbortController();
    abort.current = controller;
    setError(null);
    setResult(null);
    setDraft(null);
    setElapsed(null);
    setSteps({ privacy: { state: "active", detail: null } });
    setBusy(true);
    setSeenBefore(null);
    if (question.trim().length >= 10)
      api.findFix(projectId, question.trim()).then(setSeenBefore, () => setSeenBefore(null));
    try {
      for await (const ev of api.debugStream(projectId, question, controller.signal)) {
        if (ev.event === "run") {
          const n = ev.data.redactions;
          setSteps({ privacy: { state: "done", detail: n ? `${n} item${n === 1 ? "" : "s"} redacted` : "Nothing to redact" } });
        } else if (ev.event === "status") {
          const { step, state, detail } = ev.data;
          setSteps((s) => {
            const next = { ...s, [step]: { state, detail } };
            // A widened search starts the analysis over.
            if (step === "search" && state === "active") {
              delete next.analyze;
              delete next.quotes;
              delete next.claims;
              setDraft(null);
            }
            return next;
          });
        } else if (ev.event === "draft") {
          setDraft(ev.data);
        } else if (ev.event === "done") {
          setResult(ev.data);
          setElapsed(ev.data.elapsed_ms);
          setDraft(null);
        } else if (ev.event === "error") {
          setError(ev.data.detail);
        }
      }
    } catch (err) {
      if ((err as Error).name !== "AbortError") setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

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
            placeholder="e.g. Checkout returns 500 errors since this afternoon's deploy. What's the likely cause?"
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
          />
        </label>
        {question.length > LONG_QUESTION_CHARS && (
          <Alert kind="notice">
            Long questions crowd out evidence and are slow on local models. Keep the question short and import logs or
            chats instead, so they're searched and can be cited.
          </Alert>
        )}
        <div className="row spread">
          <p className="hint">Secrets and personal data are redacted before your question reaches the model.</p>
          <button type="submit" disabled={busy || !question.trim()}>
            {busy ? <Loader2 size={16} className="spin" /> : <Search size={16} />}
            {busy ? "Analyzing…" : "Analyze"}
          </button>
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
      {steps && (busy || !result) && <StepList steps={steps} />}
      {busy && (
        <p className="hint">
          You can leave this page: the analysis keeps running and lands in <Link to="../history">Debug history</Link>.
        </p>
      )}
      {draft && <Draft draft={draft} />}
      {error && <Alert kind="error">{error}</Alert>}
      {result && (
        <>
          {elapsed !== null && <p className="hint">Finished in {Math.round(elapsed / 1000)} s.</p>}
          <Report result={result} documents={documents ?? []} projectId={projectId} role={role} />
        </>
      )}
    </div>
  );
}
