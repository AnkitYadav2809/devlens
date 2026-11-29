import { Check, ChevronDown, ChevronRight, FlaskConical, Loader2, Play, Plus, Search, Trash2, X } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";

import {
  api,
  type DocumentSummary,
  type EvalQuestion,
  type EvalResult,
  type EvalRun,
  type InsightProject,
  type RetrievalCheck,
} from "../api";
import { fmtCompact, fmtMs, fmtPct } from "./charts";
import Redacted from "./Redacted";
import { Alert } from "./ui";

/** Search quality without the model: is each question's expected document found, and how high? */
function RetrievalPanel({ projectId, withDocument }: { projectId: string; withDocument: number }) {
  const [report, setReport] = useState<RetrievalCheck | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const check = async () => {
    setBusy(true);
    setError(null);
    try {
      setReport(await api.retrievalCheck(projectId));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="stack">
      <div className="row spread">
        <div>
          <h3 style={{ margin: 0 }}>Search quality</h3>
          <p className="hint">
            For questions with an expected document: is it found, and how high? Seconds, no model. Run it before and
            after changing anything about search.
          </p>
        </div>
        <button className="secondary" onClick={check} disabled={busy || withDocument === 0}>
          {busy ? <Loader2 size={15} className="spin" /> : <Search size={15} />} Check search
        </button>
      </div>
      {withDocument === 0 && <p className="hint">Give some questions an expected document to measure search.</p>}
      {error && <Alert kind="error">{error}</Alert>}
      {report && report.questions > 0 && (
        <>
          <div className="findings">
            {Object.entries(report.recall).map(([k, v]) => (
              <span key={k} className="badge" title={`Share of questions whose document is in the top ${k.slice(1)}`}>
                found in top {k.slice(1)}: <b>{v === null ? "–" : fmtPct(v)}</b>
              </span>
            ))}
            <span className="badge" title="Mean reciprocal rank: 1 if always first, 0.5 if always second">
              MRR <b>{report.mrr ?? "–"}</b>
            </span>
          </div>
          <ul className="list">
            {report.results.map((r) => (
              <li key={r.question_id} className="row">
                <span className={`badge ${r.rank === null ? "warn" : r.rank <= 3 ? "ok" : ""}`}>
                  {r.rank === null ? `not in top ${report.depth}` : `#${r.rank}`}
                </span>
                <span className="grow">
                  <Redacted text={r.question} />
                </span>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

function RunResults({ projectId, run }: { projectId: string; run: EvalRun }) {
  const [results, setResults] = useState<EvalResult[] | null>(null);
  useEffect(() => {
    api.evalRun(projectId, run.id).then((r) => setResults(r.results), () => setResults([]));
  }, [projectId, run.id, run.completed]);
  if (!results) return <p className="muted small">Loading…</p>;
  return (
    <ul className="list">
      {results.map((r) => (
        <li key={r.id} className="list-item" style={{ alignItems: "flex-start" }}>
          {r.passed ? <Check size={16} className="check-pass" /> : <X size={16} className="check-fail" />}
          <div className="grow stack" style={{ gap: "0.35rem" }}>
            <strong>
              <Redacted text={r.question} />
            </strong>
            <div className="row" style={{ gap: "0.35rem" }}>
              <span className={`badge ${r.checks.cited ? "ok" : "status-error"}`}>
                {r.checks.cited ? "cited sources" : "no citations"}
              </span>
              {Object.entries(r.checks.keywords).map(([k, ok]) => (
                <span key={k} className={`badge ${ok ? "ok" : "status-error"}`}>
                  {ok ? "✓" : "✗"} “{k}”
                </span>
              ))}
              {r.checks.expected_document !== null && (
                <span className={`badge ${r.checks.expected_document ? "ok" : "status-error"}`}>
                  {r.checks.expected_document ? "✓" : "✗"} expected document
                </span>
              )}
              <span className="hint">
                {fmtMs(r.latency_ms)} · {fmtCompact(r.tokens)} tokens
              </span>
            </div>
            <details>
              <summary className="small muted">Answer</summary>
              <p className="small" style={{ whiteSpace: "pre-wrap", marginTop: "0.4rem" }}>
                {r.answer ? <Redacted text={r.answer} /> : <em>No answer (timed out or failed)</em>}
              </p>
            </details>
          </div>
        </li>
      ))}
    </ul>
  );
}

export default function EvalSection({ projects }: { projects: InsightProject[] }) {
  const [projectId, setProjectId] = useState(projects[0]?.id ?? "");
  const [questions, setQuestions] = useState<EvalQuestion[]>([]);
  const [runs, setRuns] = useState<EvalRun[]>([]);
  const [documents, setDocuments] = useState<DocumentSummary[]>([]);
  const [models, setModels] = useState<string[]>([]);
  const [model, setModel] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [question, setQuestion] = useState("");
  const [keywords, setKeywords] = useState("");
  const [expectedDoc, setExpectedDoc] = useState("");
  const [canEdit, setCanEdit] = useState(false);

  useEffect(() => {
    if (!projects.some((p) => p.id === projectId)) setProjectId(projects[0]?.id ?? "");
  }, [projects, projectId]);

  useEffect(() => {
    api.models().then((m) => {
      setModels(m.chat);
      setModel((cur) => cur || m.default);
    }, () => {});
  }, []);

  useEffect(() => {
    if (!projectId) return;
    setError(null);
    api.evalQuestions(projectId).then(setQuestions, (e) => setError(e.message));
    api.evalRuns(projectId).then(setRuns, () => setRuns([]));
    api.listDocuments(projectId).then(setDocuments, () => setDocuments([]));
    api.listProjects().then((ps) => setCanEdit(ps.find((p) => p.id === projectId)?.role !== "viewer"), () => {});
  }, [projectId]);

  // Poll while a run is in progress.
  const running = runs.find((r) => r.status === "running");
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => api.evalRuns(projectId).then(setRuns, () => {}), 4000);
    return () => clearInterval(timer);
  }, [running, projectId]);

  const add = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      const kws = keywords.split(",").map((k) => k.trim()).filter(Boolean);
      const q = await api.addEvalQuestion(projectId, question.trim(), kws, expectedDoc || null);
      setQuestions((qs) => [...qs, q]);
      setQuestion("");
      setKeywords("");
      setExpectedDoc("");
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const start = async () => {
    setError(null);
    try {
      const run = await api.startEvalRun(projectId, model);
      setRuns((rs) => [run, ...rs]);
      setOpen(run.id);
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const remove = async (q: EvalQuestion) => {
    try {
      await api.deleteEvalQuestion(projectId, q.id);
      setQuestions((qs) => qs.filter((x) => x.id !== q.id));
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const docTitle = (id: string | null) => documents.find((d) => d.id === id)?.title;

  return (
    <section className="card stack" style={{ marginTop: "1rem" }}>
      <div className="card-header">
        <div>
          <h2>
            <FlaskConical size={16} style={{ verticalAlign: "-2px" }} /> Test questions & evaluations
          </h2>
          <p className="hint">
            Save questions with what a good answer must contain, then re-run them after changing the model or prompt
            to see whether answers got better or worse.
          </p>
        </div>
        <select aria-label="Project to evaluate" value={projectId} onChange={(e) => setProjectId(e.target.value)} style={{ width: "auto" }}>
          {projects.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
      </div>
      {error && <Alert kind="error">{error}</Alert>}

      <div className="dash-grid" style={{ marginTop: 0 }}>
        <div className="stack">
          <h3 style={{ margin: 0 }}>Questions ({questions.length})</h3>
          {questions.length === 0 && <p className="hint">No test questions yet.</p>}
          <ul className="list">
            {questions.map((q) => (
              <li key={q.id} className="list-item" style={{ alignItems: "flex-start" }}>
                <div className="grow stack" style={{ gap: "0.25rem" }}>
                  <span>
                    <Redacted text={q.question} />
                  </span>
                  <span className="hint">
                    Must cite a source
                    {q.expected_keywords.length > 0 && ` · mention ${q.expected_keywords.map((k) => `“${k}”`).join(", ")}`}
                    {q.expected_document_id && ` · cite ${docTitle(q.expected_document_id) ?? "a specific document"}`}
                    {q.origin && q.origin !== "manual" && (
                      <span className="badge" title="Saved automatically from a debug answer that was rated helpful or written up as a postmortem">
                        {" "}from a confirmed answer
                      </span>
                    )}
                  </span>
                </div>
                {canEdit && (
                  <button className="icon-btn danger" aria-label="Delete question" onClick={() => remove(q)}>
                    <Trash2 size={15} />
                  </button>
                )}
              </li>
            ))}
          </ul>
          {canEdit && (
            <form className="stack" onSubmit={add} style={{ gap: "0.5rem" }}>
              <input placeholder="Question, e.g. Why did checkout fail after the deploy?" required minLength={3} value={question} onChange={(e) => setQuestion(e.target.value)} />
              <input placeholder="Expected keywords, comma separated (optional)" value={keywords} onChange={(e) => setKeywords(e.target.value)} />
              <div className="row">
                <select aria-label="Expected document" value={expectedDoc} onChange={(e) => setExpectedDoc(e.target.value)}>
                  <option value="">Any document may be cited</option>
                  {documents.map((d) => (
                    <option key={d.id} value={d.id}>
                      Must cite: {d.title}
                    </option>
                  ))}
                </select>
                <button type="submit" className="secondary">
                  <Plus size={15} /> Add question
                </button>
              </div>
            </form>
          )}
        </div>

        <RetrievalPanel projectId={projectId} withDocument={questions.filter((q) => q.expected_document_id).length} />

        <div className="stack">
          <div className="row spread">
            <h3 style={{ margin: 0 }}>Runs</h3>
            {canEdit && (
              <div className="row">
                <select aria-label="Model" value={model} onChange={(e) => setModel(e.target.value)} style={{ width: "auto", flex: "none" }}>
                  {(models.length ? models : [model]).map((m) => (
                    <option key={m}>{m}</option>
                  ))}
                </select>
                <button onClick={start} disabled={Boolean(running) || questions.length === 0}>
                  {running ? <Loader2 size={15} className="spin" /> : <Play size={15} />}
                  {running ? `Running ${running.completed}/${running.total}` : "Run evaluation"}
                </button>
              </div>
            )}
          </div>
          {runs.length === 0 ? (
            <p className="hint">No runs yet. Each question takes 10–60 seconds on a local model.</p>
          ) : (
            <ul className="list">
              {runs.map((r) => {
                const rate = r.completed ? r.passed / r.completed : null;
                const expanded = open === r.id;
                return (
                  <li key={r.id} className="card" style={{ padding: "0.75rem" }}>
                    <button
                      className="link left"
                      style={{ width: "100%", color: "var(--text)" }}
                      aria-expanded={expanded}
                      onClick={() => setOpen(expanded ? null : r.id)}
                    >
                      {expanded ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
                      <span className="grow">
                        <strong>{r.model}</strong>{" "}
                        <span className="hint">
                          prompt {r.prompt_version} · {new Date(r.created_at).toLocaleString()}
                        </span>
                      </span>
                      {r.status === "running" ? (
                        <span className="badge status-running">
                          <Loader2 size={11} className="spin" /> {r.completed}/{r.total}
                        </span>
                      ) : (
                        <span className={`badge ${r.status === "done" ? (r.passed === r.total ? "ok" : "warn") : "status-error"}`}>
                          {r.status === "done" ? `${r.passed}/${r.total} passed` : "failed"}
                        </span>
                      )}
                    </button>
                    <div className="row" style={{ marginTop: "0.5rem", gap: "1rem" }}>
                      <div className="progress grow" title="Pass rate">
                        <span style={{ width: `${(rate ?? 0) * 100}%` }} />
                      </div>
                      <span className="hint nowrap">
                        score {fmtPct(r.avg_score)} · {fmtMs(r.avg_latency_ms)} avg · {fmtCompact(r.total_tokens)} tokens
                      </span>
                    </div>
                    {expanded && (
                      <div style={{ marginTop: "0.75rem" }}>
                        <RunResults projectId={projectId} run={r} />
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </div>
    </section>
  );
}
