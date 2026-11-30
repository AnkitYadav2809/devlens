import { ShieldCheck } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { api, type AuditItem } from "../api";
import { Alert, Avatar, EmptyState, hueOf } from "./ui";

/** audit_event action → words, for the ones people meet most. */
const WORDS: Record<string, string> = {
  project_created: "created the project", project_renamed: "renamed the project", member_invited: "invited someone",
  invite_accepted: "joined via an invite", invite_revoked: "revoked an invite", role_changed: "changed a role",
  member_removed: "removed a member", incident_created: "opened an incident", incident_opened: "opened an incident",
  incident_resolved: "resolved an incident", incident_reopened: "reopened an incident", oncall_changed: "changed who's on call",
  connector_created: "connected a source", connector_deleted: "removed a source", import_confirmed: "imported knowledge",
  document_deleted: "deleted a document", mcp_toggled: "changed MCP access", screenshot_read: "read a screenshot",
};

function words(action: string) {
  return WORDS[action] ?? action.replace(/_/g, " ");
}

function when(iso: string) {
  return new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
}

/** Admins: who did what, across every project they administer. */
export default function ActivityLog() {
  const [items, setItems] = useState<AuditItem[]>([]);
  const [more, setMore] = useState(false);
  const [actions, setActions] = useState<string[]>([]);
  const [projects, setProjects] = useState<{ id: string; name: string }[]>([]);
  const [project, setProject] = useState("");
  const [action, setAction] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback((before?: string) => {
    setLoading(true);
    api.activity({ project_id: project || undefined, action: action || undefined, before }).then((r) => {
      setItems((list) => (before ? [...list, ...r.items] : r.items));
      setMore(r.more);
      setActions(r.actions);
      setProjects(r.projects);
    }, (e) => setError((e as Error).message)).finally(() => setLoading(false));
  }, [project, action]);
  useEffect(() => load(), [load]);

  if (error) return <Alert kind="error">{error}</Alert>;
  if (!loading && projects.length === 0) {
    return (
      <EmptyState icon={ShieldCheck} title="Only for admins">
        <p>The activity log covers projects you administer. You aren't an admin of any yet.</p>
      </EmptyState>
    );
  }
  return (
    <div className="stack">
      <div className="filters">
        <select value={project} onChange={(e) => setProject(e.target.value)} aria-label="Project">
          <option value="">All my admin projects</option>
          {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
        <select value={action} onChange={(e) => setAction(e.target.value)} aria-label="Action">
          <option value="">Every action</option>
          {actions.map((a) => <option key={a} value={a}>{words(a)}</option>)}
        </select>
      </div>
      <ol className="activity-feed">
        {items.map((e) => (
          <li key={e.id}>
            <Avatar label={e.who} small />
            <div className="activity-text">
              <span><strong>{e.who}</strong> {words(e.action)}</span>
              <span className="hint">
                <Link to={`/projects/${e.project_id}/overview`} className="activity-project" style={{ ["--hue" as string]: hueOf(e.project) }}>
                  {e.project}
                </Link>{" "}
                · {when(e.created_at)}
              </span>
            </div>
          </li>
        ))}
      </ol>
      {!loading && items.length === 0 && <p className="hint">Nothing recorded for this filter.</p>}
      {more && (
        <button className="secondary" disabled={loading} onClick={() => load(items[items.length - 1]?.created_at)}>
          Show older
        </button>
      )}
    </div>
  );
}
