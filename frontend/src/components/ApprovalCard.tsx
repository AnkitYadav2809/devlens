import { CheckCircle2, ExternalLink, Loader2, ShieldCheck, X, XCircle } from "lucide-react";
import { useState } from "react";

import { api, atLeast, type ActionRequest, type Role } from "../api";
import { Alert } from "./ui";

export type ActionOutcome = { kind: string; status: string; result: Record<string, string> | null };

/**
 * The agent proposes filing its report as an issue; the run is paused until someone decides.
 * The draft can be edited before approving. Approving resumes the run, which files it; the
 * outcome arrives on the run's event stream.
 */
export function ApprovalCard({
  projectId,
  request,
  role,
  outcome,
}: {
  projectId: string;
  request: ActionRequest;
  role: Role;
  outcome: ActionOutcome | null;
}) {
  const [title, setTitle] = useState(request.payload.title);
  const [body, setBody] = useState(request.payload.body);
  const [jiraProject, setJiraProject] = useState(request.payload.jira_project ?? "");
  const [busy, setBusy] = useState<"approve" | "reject" | null>(null);
  const [decided, setDecided] = useState<string | null>(request.status === "pending" ? null : request.status);
  const [error, setError] = useState<string | null>(null);
  const target = request.payload.target;
  const isJira = target.kind === "jira";
  const canDecide = atLeast(role, "member");

  const decide = async (approve: boolean) => {
    setBusy(approve ? "approve" : "reject");
    setError(null);
    try {
      const r = approve
        ? await api.approveAction(projectId, request.action_id, {
            title,
            body,
            ...(isJira && jiraProject ? { jira_project: jiraProject } : {}),
          })
        : await api.rejectAction(projectId, request.action_id);
      setDecided(r.status);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(null);
    }
  };

  if (outcome) {
    const url = outcome.result?.url;
    return (
      <section className={`card stack approval ${outcome.status}`} aria-live="polite">
        <div className="row" style={{ gap: "0.5rem" }}>
          {outcome.status === "done" ? <CheckCircle2 size={17} /> : <XCircle size={17} />}
          <strong className="grow">
            {outcome.status === "done"
              ? `Filed${outcome.result?.key ? ` as ${outcome.result.key}` : ""}`
              : outcome.status === "rejected"
                ? "Not filed: the proposal was rejected"
                : outcome.status === "skipped"
                  ? "No issue drafted"
                  : "Filing failed"}
          </strong>
          {url && (
            <a href={url} target="_blank" rel="noreferrer" className="row" style={{ gap: "0.3rem" }}>
              Open <ExternalLink size={13} />
            </a>
          )}
        </div>
        {outcome.result?.detail && <p className="hint">{outcome.result.detail}</p>}
      </section>
    );
  }

  return (
    <section className="card stack approval pending" aria-label="Approval needed">
      <div className="row" style={{ gap: "0.5rem" }}>
        <ShieldCheck size={17} />
        <div className="grow">
          <h2>Approval needed: file this as an issue?</h2>
          <p className="hint">
            The agent drafted an issue for{" "}
            <b>
              {target.name}
              {target.where ? ` (${target.where})` : ""}
            </b>
            . The run is paused: nothing is filed until a member approves. Names and secrets stay redacted.
          </p>
        </div>
      </div>
      {decided ? (
        <p className="hint row" style={{ gap: "0.4rem" }}>
          <Loader2 size={14} className="spin" />
          {decided === "approved" ? "Approved: filing it…" : "Rejected: finishing the run…"}
        </p>
      ) : (
        <>
          <label>
            Title
            <input value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} disabled={!canDecide} />
          </label>
          <label>
            Description
            <textarea rows={10} value={body} onChange={(e) => setBody(e.target.value)} disabled={!canDecide} />
          </label>
          {isJira && (
            <label>
              Jira project key
              <input
                value={jiraProject}
                placeholder="e.g. OPS"
                onChange={(e) => setJiraProject(e.target.value.toUpperCase())}
                disabled={!canDecide}
              />
            </label>
          )}
          {error && <Alert kind="error">{error}</Alert>}
          {canDecide ? (
            <div className="row spread">
              <button type="button" className="ghost" onClick={() => decide(false)} disabled={busy !== null}>
                {busy === "reject" ? <Loader2 size={15} className="spin" /> : <X size={15} />} Reject
              </button>
              <button
                type="button"
                onClick={() => decide(true)}
                disabled={busy !== null || title.trim().length < 3 || !body.trim() || (isJira && !jiraProject)}
              >
                {busy === "approve" ? <Loader2 size={15} className="spin" /> : <CheckCircle2 size={15} />} Approve and file
              </button>
            </div>
          ) : (
            <p className="hint">A member or admin can approve or reject this.</p>
          )}
        </>
      )}
    </section>
  );
}
