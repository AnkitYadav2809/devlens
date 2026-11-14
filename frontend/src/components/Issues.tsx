import { CheckCircle2, ExternalLink, Loader2, Send, SquarePen } from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";

import { api, type IssueLink, type IssueSource, type IssueSourceKind, type IssueTarget, type JiraProject } from "../api";
import { Dialog, DialogHeader } from "./Dialog";
import { Alert } from "./ui";

/** Issues already filed from one answer, kept in step as new ones are created. */
export function useIssueLinks(projectId: string, kind: IssueSourceKind, id: string | null) {
  const [links, setLinks] = useState<IssueLink[]>([]);
  useEffect(() => {
    if (!id) return;
    api.issueLinks(projectId, kind, id).then(setLinks, () => setLinks([]));
  }, [projectId, kind, id]);
  const add = useCallback((link: IssueLink) => setLinks((ls) => [...ls, link]), []);
  return { links, add };
}

function IssueDialog({
  projectId,
  source,
  onClose,
  onCreated,
}: {
  projectId: string;
  source: IssueSource;
  onClose: () => void;
  onCreated: (link: IssueLink) => void;
}) {
  const [targets, setTargets] = useState<IssueTarget[] | null>(null);
  const [targetId, setTargetId] = useState("");
  const [projects, setProjects] = useState<JiraProject[] | null>(null);
  const [jiraProject, setJiraProject] = useState("");
  const [issueType, setIssueType] = useState("");
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [labels, setLabels] = useState("");
  const [existing, setExisting] = useState<IssueLink[]>([]);
  const [again, setAgain] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [created, setCreated] = useState<IssueLink | null>(null);

  useEffect(() => {
    api.issueTargets(projectId).then((ts) => {
      setTargets(ts);
      if (ts.length) setTargetId(ts[0].connector_id);
    }, (e) => setError(e.message));
    api.draftIssue(projectId, source).then((d) => {
      setTitle(d.title);
      setBody(d.body);
      setExisting(d.existing.filter((l) => l.item === source.item));
    }, (e) => setError(e.message));
    // By value: callers pass a new object each render, and a reload would wipe edits.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, source.kind, source.id, source.item]);

  const target = targets?.find((t) => t.connector_id === targetId);

  useEffect(() => {
    setProjects(null);
    if (target?.kind !== "jira") return;
    api.jiraProjects(projectId, target.connector_id).then((ps) => {
      setProjects(ps);
      const first = ps[0];
      setJiraProject(first?.key ?? "");
      setIssueType(first?.issue_types.find((t) => /bug|task/i.test(t)) ?? first?.issue_types[0] ?? "");
    }, (e) => setError(e.message));
  }, [projectId, target?.kind, target?.connector_id]);

  const duplicate = existing.some((l) => l.connector_id === targetId);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const link = await api.createIssue(projectId, source, {
        connector_id: targetId,
        title: title.trim(),
        body: body.trim(),
        labels: labels.split(",").map((l) => l.trim()).filter(Boolean),
        ...(target?.kind === "jira" ? { jira_project: jiraProject, jira_issue_type: issueType } : {}),
        allow_duplicate: again,
      });
      setCreated(link);
      onCreated(link);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const types = projects?.find((p) => p.key === jiraProject)?.issue_types ?? [];

  if (created)
    return (
      <Dialog label="Issue created" onClose={onClose}>
        <DialogHeader title="Issue created" kind={created.provider} onClose={onClose} />
        <div className="success" role="status">
          <CheckCircle2 size={16} />
          <div>
            Filed as{" "}
            <a href={created.url} target="_blank" rel="noreferrer">
              <strong>{created.key}</strong> <ExternalLink size={12} />
            </a>
            : {created.title}
          </div>
        </div>
        <div className="dialog-footer">
          <span />
          <button type="button" onClick={onClose}>
            Done
          </button>
        </div>
      </Dialog>
    );

  return (
    <Dialog label="Create issue" onClose={busy ? () => {} : onClose}>
      <form className="connector-form" onSubmit={submit}>
        <DialogHeader
          title="Create issue"
          subtitle="Review and edit before filing. Nothing is sent until you press Create; names and secrets stay redacted."
          kind={target?.kind}
          onClose={onClose}
          disabled={busy}
        />
        {targets && targets.length === 0 ? (
          <Alert kind="notice">
            Connect a GitHub repository or a Jira site first, in{" "}
            <Link to={`/projects/${projectId}/connectors`} onClick={onClose}>
              Connectors
            </Link>
            .
          </Alert>
        ) : (
          <div className="form-fields">
            <div className="row issue-where">
              <label className="grow">
                File in
                <select value={targetId} onChange={(e) => setTargetId(e.target.value)} disabled={!targets}>
                  {targets?.map((t) => (
                    <option key={t.connector_id} value={t.connector_id}>
                      {t.kind === "github" ? "GitHub" : "Jira"}: {t.where || t.name}
                    </option>
                  ))}
                </select>
              </label>
              {target?.kind === "jira" && (
                <>
                  <label>
                    Project
                    <select required value={jiraProject} disabled={!projects} onChange={(e) => {
                      setJiraProject(e.target.value);
                      const p = projects?.find((x) => x.key === e.target.value);
                      setIssueType(p?.issue_types.find((t) => /bug|task/i.test(t)) ?? p?.issue_types[0] ?? "");
                    }}>
                      {!projects && <option>Loading…</option>}
                      {projects?.map((p) => (
                        <option key={p.key} value={p.key}>
                          {p.key}: {p.name}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    Type
                    <select required value={issueType} onChange={(e) => setIssueType(e.target.value)} disabled={!types.length}>
                      {types.map((t) => (
                        <option key={t}>{t}</option>
                      ))}
                    </select>
                  </label>
                </>
              )}
            </div>
            <label>
              Title
              <input required minLength={3} maxLength={200} value={title} placeholder="Loading the draft…" onChange={(e) => setTitle(e.target.value)} />
            </label>
            <label>
              <span>
                Description <span className="muted">(Markdown)</span>
              </span>
              <textarea className="issue-body" required rows={14} value={body} onChange={(e) => setBody(e.target.value)} />
            </label>
            <label>
              <span>
                Labels <span className="muted">(optional, comma-separated)</span>
              </span>
              <input placeholder="bug, devlens" value={labels} onChange={(e) => setLabels(e.target.value)} />
            </label>
            {existing.length > 0 && (
              <Alert kind="notice">
                Already filed from this: {existing.map((l, i) => (
                  <span key={l.id}>
                    {i > 0 && ", "}
                    <a href={l.url} target="_blank" rel="noreferrer">
                      {l.key}
                    </a>
                  </span>
                ))}
                .
                {duplicate && (
                  <label className="switch" style={{ marginTop: "0.4rem" }}>
                    <input type="checkbox" checked={again} onChange={(e) => setAgain(e.target.checked)} />
                    <span>File it again anyway</span>
                  </label>
                )}
              </Alert>
            )}
          </div>
        )}
        {error && <Alert kind="error">{error}</Alert>}
        <div className="dialog-footer">
          <span className="hint">Filed as the connected {target?.kind === "jira" ? "Jira account" : "GitHub App or token"}.</span>
          <div className="row">
            <button type="button" className="secondary" onClick={onClose} disabled={busy}>
              Cancel
            </button>
            <button type="submit" disabled={busy || !targets?.length || !title.trim() || (duplicate && !again) || (target?.kind === "jira" && !issueType)}>
              {busy ? <Loader2 size={16} className="spin" /> : <Send size={16} />} {busy ? "Creating…" : "Create issue"}
            </button>
          </div>
        </div>
      </form>
    </Dialog>
  );
}

/** "Create issue" for one answer (or one cause / action item), with links to what was already filed. */
export function IssueButton({
  projectId,
  source,
  links,
  onCreated,
  label = "Create issue",
  compact = false,
}: {
  projectId: string;
  source: IssueSource;
  links: IssueLink[];
  onCreated: (link: IssueLink) => void;
  label?: string;
  compact?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const mine = links.filter((l) => l.item === source.item);
  return (
    <span className="issue-button">
      {mine.map((l) => (
        <a key={l.id} href={l.url} target="_blank" rel="noreferrer" className="issue-chip" title={l.title}>
          {l.key} <ExternalLink size={11} />
        </a>
      ))}
      <button
        type="button"
        className={compact ? "icon-btn" : "ghost sm"}
        aria-label={compact ? label : undefined}
        title={label}
        onClick={() => setOpen(true)}
      >
        <SquarePen size={14} /> {!compact && (mine.length ? "File again" : label)}
      </button>
      {open && <IssueDialog projectId={projectId} source={source} onClose={() => setOpen(false)} onCreated={onCreated} />}
    </span>
  );
}
