import { Plug, Siren, Trash2 } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";

import { api, type AuditEvent, type Project } from "../api";
import { Alert, Avatar } from "./ui";

const ACTION_TEXT: Record<string, string> = {
  project_created: "created the project",
  project_renamed: "renamed the project",
  member_invited: "sent an invite",
  invite_accepted: "joined via invite",
  invite_revoked: "revoked an invite",
  role_changed: "changed a member's role",
  member_removed: "removed a member",
  member_left: "left the project",
  import_previewed: "uploaded a file for review",
  import_confirmed: "imported a document",
  import_discarded: "discarded an upload",
  document_deleted: "deleted a document",
  debug_run: "ran a debug analysis",
  debug_run_deleted: "deleted a debug run",
  chat_message: "asked the chatbot",
  eval_started: "started an evaluation run",
  budget_alert: "sent a budget alert",
  connector_added: "connected a source",
  connector_updated: "edited a source",
  connector_disconnected: "disconnected a source",
  connector_removed: "removed a source",
  connector_synced: "synced a source",
  issue_created: "created an issue",
  mcp_enabled: "turned on MCP access",
  mcp_disabled: "turned off MCP access",
  mcp_tool: "used DevLens from an AI tool",
  oncall_changed: "changed who's on call",
  incident_created: "opened an incident",
  incident_resolved: "resolved an incident",
};

/** Who's paged when an incident opens: they're told, and each incident gets its own channel. */
function OncallCard({ project, onChange }: { project: Project; onChange: () => void }) {
  const [people, setPeople] = useState<{ id: string; name: string }[]>([]);
  const [who, setWho] = useState(project.oncall_user_id ?? "");
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api.teamMembers(project.id).then((list) => setPeople(list.filter((m) => !m.agent)), () => {});
  }, [project.id]);
  const save = async (value: string) => {
    setWho(value);
    setSaved(false);
    setError(null);
    try {
      await api.setOncall(project.id, value || null);
      setSaved(true);
      onChange();
    } catch (err) {
      setError((err as Error).message);
    }
  };
  return (
    <section className="card stack settings-oncall">
      <h2 className="row" style={{ gap: "0.45rem" }}><Siren size={17} /> On call</h2>
      <p className="hint">
        When an incident opens, DevLens gives it its own channel, pages this person there, and posts a postmortem
        reminder once it's resolved.
      </p>
      <div className="row">
        <select value={who} onChange={(e) => save(e.target.value)} aria-label="On call">
          <option value="">Nobody</option>
          {people.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
        {who && <Avatar label={people.find((p) => p.id === who)?.name ?? "?"} small />}
      </div>
      {saved && <Alert kind="success">Saved.</Alert>}
      {error && <Alert kind="error">{error}</Alert>}
    </section>
  );
}

export default function SettingsPanel({ project, onChange }: { project: Project; onChange: () => void }) {
  const navigate = useNavigate();
  const [name, setName] = useState(project.name);
  const [confirmName, setConfirmName] = useState("");
  const [events, setEvents] = useState<AuditEvent[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [mcp, setMcp] = useState(Boolean(project.mcp_enabled));
  const [mcpBusy, setMcpBusy] = useState(false);

  const toggleMcp = async () => {
    setMcpBusy(true);
    setError(null);
    try {
      setMcp((await api.setMcp(project.id, !mcp)).enabled);
      onChange();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setMcpBusy(false);
    }
  };

  useEffect(() => {
    api.listAudit(project.id).then(setEvents, (e) => setError(e.message));
  }, [project.id]);

  const rename = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      await api.renameProject(project.id, name.trim());
      setMessage("Project renamed.");
      onChange();
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const remove = async () => {
    setError(null);
    try {
      await api.deleteProject(project.id);
      navigate("/", { replace: true });
    } catch (err) {
      setError((err as Error).message);
    }
  };

  return (
    <div className="stack">
      {error && <Alert kind="error">{error}</Alert>}
      {message && <Alert kind="success">{message}</Alert>}

      <div className="settings-layout">
      <form className="card stack settings-name" onSubmit={rename}>
        <h2>Project name</h2>
        <div className="row">
          <input required maxLength={200} value={name} onChange={(e) => setName(e.target.value)} />
          <button type="submit" disabled={!name.trim() || name.trim() === project.name}>
            Rename
          </button>
        </div>
      </form>

      <OncallCard project={project} onChange={onChange} />

      <section className="card stack settings-mcp">
        <h2 className="row" style={{ gap: "0.45rem" }}>
          <Plug size={17} /> MCP access
        </h2>
        <p className="hint">
          Lets members use this project from AI tools like Claude Code, Claude Desktop or Cursor, with a personal token
          from their <Link to="/profile">Profile</Link>. Read-only: search, documents, postmortems, incidents and CI/CD.
          They get the same redacted text DevLens's model sees, but it goes to that tool's model, outside DevLens.
          Every use is in the activity log.
        </p>
        <label className="switch">
          <input type="checkbox" checked={mcp} disabled={mcpBusy} onChange={toggleMcp} />
          <span>{mcp ? "On: members' AI tools can read this project" : "Off"}</span>
        </label>
      </section>

      <section className="card stack settings-activity">
        <h2>Activity</h2>
        <p className="hint">Metadata only: who did what and when. Content is never logged.</p>
        {events === null ? (
          <p className="muted">Loading…</p>
        ) : events.length === 0 ? (
          <p className="muted">No activity yet.</p>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <tbody>
                {events.map((e, i) => (
                  <tr key={i}>
                    <td>
                      <span className="row">
                        <Avatar label={e.user_id === "system" ? "DevLens" : e.user_email ?? "?"} small />
                        <span className="grow">
                          <strong>{e.user_id === "system" ? "DevLens" : e.user_email ?? "Deleted user"}</strong>{" "}
                          {ACTION_TEXT[e.action] ?? e.action.replace(/_/g, " ")}
                          {typeof e.details.role === "string" && (
                            <span className={`badge role-${e.details.role}`}>{e.details.role}</span>
                          )}
                        </span>
                      </span>
                    </td>
                    <td className="muted small nowrap" style={{ textAlign: "right" }}>
                      {new Date(e.created_at).toLocaleString()}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="card stack danger-zone settings-danger">
        <h2>Delete project</h2>
        <p className="hint">
          Permanently deletes all documents, chats, debug runs and the activity log for everyone. Type the project
          name to confirm.
        </p>
        <div className="row">
          <input value={confirmName} onChange={(e) => setConfirmName(e.target.value)} placeholder={project.name} />
          <button className="danger-solid" disabled={confirmName !== project.name} onClick={remove}>
            <Trash2 size={15} /> Delete project
          </button>
        </div>
      </section>
      </div>
    </div>
  );
}
