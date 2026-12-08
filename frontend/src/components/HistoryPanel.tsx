import { Bot, ChevronDown, ChevronRight, History, RotateCcw, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import { api, type DebugRun, type DocumentSummary, type Role } from "../api";
import { useAuth } from "../auth";
import { FixesList } from "./FixPullRequest";
import Redacted from "./Redacted";
import Report from "./Report";
import { Alert, EmptyState } from "./ui";

export default function HistoryPanel({ projectId, role }: { projectId: string; role: Role }) {
  const { user } = useAuth();
  const [runs, setRuns] = useState<DebugRun[] | null>(null);
  const [documents, setDocuments] = useState<DocumentSummary[]>([]);
  const [open, setOpen] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const navigate = useNavigate();

  useEffect(() => {
    api.listRuns(projectId).then(setRuns, (e) => setError(e.message));
    api.listDocuments(projectId).then(setDocuments, () => {});
  }, [projectId]);

  const remove = async (run: DebugRun) => {
    if (!window.confirm("Delete this run and its stored results?")) return;
    try {
      await api.deleteRun(projectId, run.run_id);
      setRuns((rs) => rs?.filter((r) => r.run_id !== run.run_id) ?? null);
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const resume = async (run: DebugRun) => {
    try {
      await api.resumeRun(projectId, run.run_id);
      // The Debug page follows it from here, like any run in progress.
      navigate(`../debug?run=${run.run_id}`);
    } catch (err) {
      setError((err as Error).message);
    }
  };

  if (error) return <Alert kind="error">{error}</Alert>;
  if (runs === null) return <p className="muted">Loading…</p>;
  if (runs.length === 0)
    return (
      <div className="stack">
        <FixesList projectId={projectId} />
        <EmptyState icon={History} title="No debug runs yet">
          <p>Analyses from the Debug page are kept here for the whole team.</p>
        </EmptyState>
      </div>
    );

  return (
    <div className="stack">
    <FixesList projectId={projectId} />
    <ul className="list">
      {runs.map((run) => {
        const expanded = open === run.run_id;
        return (
          <li key={run.run_id} className="card">
            <div className="row">
              <button
                className="link left grow"
                aria-expanded={expanded}
                onClick={() => setOpen(expanded ? null : run.run_id)}
              >
                {expanded ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
                <Redacted text={run.question.length > 140 ? run.question.slice(0, 140) + "…" : run.question} />
              </button>
              {run.mode === "investigate" && (
                <span className="kind-chip" title="Investigated by the agent">
                  <Bot size={11} /> agent
                </span>
              )}
              <span className={`badge status-${run.status}`}>{run.status.replace("_", " ")}</span>
              {(run.status === "running" || run.status === "awaiting_approval") && (
                <Link to={`../debug?run=${run.run_id}`} className="badge accent">
                  {run.status === "running" ? "Watch progress" : "Review"}
                </Link>
              )}
              {run.resumable && (run.user_id === user?.id || role === "admin") && (
                <button
                  className="badge accent"
                  title="Carry on from the step that failed, keeping the evidence already found"
                  onClick={() => resume(run)}
                >
                  <RotateCcw size={11} /> Resume
                </button>
              )}
              <span className="muted small nowrap">{new Date(run.created_at).toLocaleString()}</span>
              {(run.user_id === user?.id || role === "admin") && (
                <button className="icon-btn danger" aria-label="Delete run" onClick={() => remove(run)}>
                  <Trash2 size={16} />
                </button>
              )}
            </div>
            {expanded && <Report result={run} documents={documents} projectId={projectId} feedback={run.feedback} role={role} />}
          </li>
        );
      })}
    </ul>
    </div>
  );
}
