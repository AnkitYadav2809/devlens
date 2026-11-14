import { Trash2 } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";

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
};

export default function SettingsPanel({ project, onChange }: { project: Project; onChange: () => void }) {
  const navigate = useNavigate();
  const [name, setName] = useState(project.name);
  const [confirmName, setConfirmName] = useState("");
  const [events, setEvents] = useState<AuditEvent[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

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
