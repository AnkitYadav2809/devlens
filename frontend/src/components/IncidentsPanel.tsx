import {
  BookOpenCheck,
  AlertOctagon,
  ArrowDown,
  ArrowUp,
  Bug,
  CheckCircle2,
  ClipboardCopy,
  Download,
  FileText,
  Flag,
  GitCommit,
  Loader2,
  MessageSquare,
  Pencil,
  Plus,
  RefreshCw,
  Rocket,
  RotateCcw,
  Search,
  Siren,
  Trash2,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { api, atLeast, type DocumentSummary, type EventType, type Incident, type IncidentEvent, type Role } from "../api";
import { useAuth } from "../auth";
import Redacted from "./Redacted";
import { Alert, EmptyState } from "./ui";

const SEVERITIES = ["low", "medium", "high", "critical"] as const;
export const EVENT_TYPES: { key: EventType; label: string; icon: LucideIcon }[] = [
  { key: "report", label: "Report", icon: Flag },
  { key: "investigation", label: "Investigation", icon: Search },
  { key: "change", label: "Change", icon: GitCommit },
  { key: "deploy", label: "Deploy", icon: Rocket },
  { key: "fix", label: "Fix", icon: Wrench },
  { key: "decision", label: "Decision", icon: CheckCircle2 },
  { key: "resolution", label: "Resolution", icon: CheckCircle2 },
  { key: "communication", label: "Communication", icon: MessageSquare },
  { key: "other", label: "Other", icon: Bug },
];
const typeOf = (k: string) => EVENT_TYPES.find((t) => t.key === k) ?? EVENT_TYPES[EVENT_TYPES.length - 1];

function DocumentPicker({
  documents,
  selected,
  onChange,
}: {
  documents: DocumentSummary[];
  selected: string[];
  onChange: (ids: string[]) => void;
}) {
  if (!documents.length) return <p className="hint">No documents yet: import the incident's chats or logs first.</p>;
  return (
    <div className="doc-picker">
      {documents.map((d) => (
        <label key={d.id}>
          <input
            type="checkbox"
            checked={selected.includes(d.id)}
            onChange={() => onChange(selected.includes(d.id) ? selected.filter((x) => x !== d.id) : [...selected, d.id])}
          />
          <FileText size={14} className="muted" />
          <span className="grow">{d.title}</span>
          <span className="hint">{d.chunk_count} passages</span>
        </label>
      ))}
    </div>
  );
}

// ---------- list ----------

function IncidentList({ projectId, role }: { projectId: string; role: Role }) {
  const navigate = useNavigate();
  const [status, setStatus] = useState<"open" | "resolved" | "all">("open");
  const [incidents, setIncidents] = useState<Incident[] | null>(null);
  const [documents, setDocuments] = useState<DocumentSummary[]>([]);
  const [creating, setCreating] = useState(false);
  const [title, setTitle] = useState("");
  const [severity, setSeverity] = useState<Incident["severity"]>(null);
  const [docs, setDocs] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const canEdit = atLeast(role, "member");

  useEffect(() => {
    setIncidents(null);
    api.incidents(projectId, status === "all" ? undefined : status).then(setIncidents, (e) => setError(e.message));
  }, [projectId, status]);

  useEffect(() => {
    api.listDocuments(projectId).then(setDocuments, () => {});
  }, [projectId]);

  const create = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      const incident = await api.createIncident(projectId, title.trim(), docs, severity);
      navigate(incident.id);
    } catch (err) {
      setError((err as Error).message);
    }
  };

  return (
    <div className="stack">
      <div className="filters" style={{ marginBottom: 0 }}>
        <div className="segmented" role="group" aria-label="Status">
          {(["open", "resolved", "all"] as const).map((s) => (
            <button key={s} className={status === s ? "on" : ""} aria-pressed={status === s} onClick={() => setStatus(s)}>
              {s[0].toUpperCase() + s.slice(1)}
            </button>
          ))}
        </div>
        <span className="spacer" />
        {canEdit && !creating && (
          <button onClick={() => setCreating(true)}>
            <Plus size={16} /> New incident
          </button>
        )}
      </div>

      {creating && (
        <form className="card stack" onSubmit={create}>
          <div>
            <h2>New incident</h2>
            <p className="hint">
              Pick the chats and logs that cover it. DevLens builds a timeline from them, keeping only events it can quote.
            </p>
          </div>
          <div className="row">
            <input required minLength={3} maxLength={200} placeholder="What happened? e.g. Checkout 500s after the 14:00 deploy" value={title} onChange={(e) => setTitle(e.target.value)} />
            <select aria-label="Severity" value={severity ?? ""} onChange={(e) => setSeverity((e.target.value || null) as Incident["severity"])} style={{ flex: "none", width: "auto" }}>
              <option value="">Severity</option>
              {SEVERITIES.map((s) => (
                <option key={s} value={s}>
                  {s[0].toUpperCase() + s.slice(1)}
                </option>
              ))}
            </select>
          </div>
          <DocumentPicker documents={documents} selected={docs} onChange={setDocs} />
          <div className="row">
            <button type="submit">{docs.length ? "Create and build timeline" : "Create without a timeline"}</button>
            <button type="button" className="ghost" onClick={() => setCreating(false)}>
              Cancel
            </button>
          </div>
        </form>
      )}

      {error && <Alert kind="error">{error}</Alert>}
      {incidents === null ? (
        <p className="muted">Loading…</p>
      ) : incidents.length === 0 ? (
        <EmptyState icon={Siren} title={status === "open" ? "No open incidents" : "No incidents"}>
          <p>Turn an incident's chats and logs into a who-did-what-when timeline and a postmortem draft.</p>
        </EmptyState>
      ) : (
        <ul className="list">
          {incidents.map((i) => (
            <li key={i.id}>
              <Link to={i.id} className="list-item">
                <AlertOctagon
                  size={18}
                  className={i.status === "resolved" ? "check-pass" : i.severity === "critical" || i.severity === "high" ? "check-fail" : "muted"}
                />
                <span className="grow">
                  <strong>
                    <Redacted text={i.title} />
                  </strong>
                  <span className="hint" style={{ display: "block" }}>
                    {i.generation_status === "running"
                      ? `Building timeline… ${i.progress}/${i.total}`
                      : `${i.event_count} events · updated ${new Date(i.updated_at).toLocaleString()}`}
                  </span>
                </span>
                {i.severity && <span className="badge">{i.severity}</span>}
                <span className={`badge ${i.status === "resolved" ? "ok" : "warn"}`}>{i.status}</span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// ---------- detail ----------

const EMPTY_EVENT = { time_text: "", actor: "", event_type: "other" as EventType, description: "" };

function EventForm({
  initial,
  onSave,
  onCancel,
  submitLabel,
}: {
  initial: typeof EMPTY_EVENT;
  onSave: (e: typeof EMPTY_EVENT) => Promise<void>;
  onCancel?: () => void;
  submitLabel: string;
}) {
  const [e, setE] = useState(initial);
  const [busy, setBusy] = useState(false);
  const submit = async (ev: FormEvent) => {
    ev.preventDefault();
    setBusy(true);
    try {
      await onSave(e);
      if (!onCancel) setE(EMPTY_EVENT);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form className="event-form" onSubmit={submit}>
      <div className="row">
        <input placeholder="When (e.g. 14:05)" maxLength={64} value={e.time_text} onChange={(x) => setE({ ...e, time_text: x.target.value })} style={{ flex: "0 1 140px" }} />
        <input placeholder="Who" maxLength={100} value={e.actor} onChange={(x) => setE({ ...e, actor: x.target.value })} style={{ flex: "0 1 160px" }} />
        <select aria-label="Event type" value={e.event_type} onChange={(x) => setE({ ...e, event_type: x.target.value as EventType })} style={{ flex: "0 1 160px" }}>
          {EVENT_TYPES.map((t) => (
            <option key={t.key} value={t.key}>
              {t.label}
            </option>
          ))}
        </select>
      </div>
      <input required maxLength={500} placeholder="What happened" value={e.description} onChange={(x) => setE({ ...e, description: x.target.value })} />
      <div className="row">
        <button type="submit" className="sm" disabled={busy || !e.description.trim()}>
          {submitLabel}
        </button>
        {onCancel && (
          <button type="button" className="ghost sm" onClick={onCancel}>
            Cancel
          </button>
        )}
        <span className="hint">Names and secrets are redacted when saved.</span>
      </div>
    </form>
  );
}

function IncidentDetail({ projectId, incidentId, role }: { projectId: string; incidentId: string; role: Role }) {
  const navigate = useNavigate();
  const { user } = useAuth();
  const [incident, setIncident] = useState<(Incident & {
    events: IncidentEvent[];
    links?: { kind: string; ref_id: string }[];
    resolve_hint?: string | null;
  }) | null>(null);
  const [documents, setDocuments] = useState<DocumentSummary[]>([]);
  const [editing, setEditing] = useState<string | null>(null);
  const [regenDocs, setRegenDocs] = useState<string[] | null>(null);
  const [summary, setSummary] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  // The postmortem written from this incident, if there is one.
  const [postmortemId, setPostmortemId] = useState<string | null | undefined>(undefined);
  const canEdit = atLeast(role, "member");

  const load = useCallback(
    () => api.incident(projectId, incidentId).then(setIncident, (e) => setError(e.message)),
    [projectId, incidentId],
  );
  useEffect(() => {
    load();
    api.listDocuments(projectId).then(setDocuments, () => {});
    api.postmortems(projectId).then(
      (pms) => setPostmortemId(pms.find((p) => p.incident_id === incidentId)?.id ?? null),
      () => setPostmortemId(null),
    );
  }, [load, projectId, incidentId]);

  // Poll while the timeline is being built.
  useEffect(() => {
    if (incident?.generation_status !== "running") return;
    const timer = setInterval(load, 3000);
    return () => clearInterval(timer);
  }, [incident?.generation_status, load]);

  const run = async (action: () => Promise<unknown>, done?: string) => {
    setError(null);
    setMessage(null);
    try {
      await action();
      if (done) setMessage(done);
    } catch (err) {
      setError((err as Error).message);
    }
  };

  if (error && !incident) return <Alert kind="error">{error}</Alert>;
  if (!incident) return <p className="muted">Loading…</p>;

  const titles = new Map(documents.map((d) => [d.id, d.title]));
  const events = incident.events;
  const building = incident.generation_status === "running";

  const patch = (p: Parameters<typeof api.updateIncident>[2]) =>
    run(async () => {
      const updated = await api.updateIncident(projectId, incidentId, p);
      setIncident((i) => (i ? { ...i, ...updated } : i));
    });

  const move = (index: number, delta: number) =>
    run(async () => {
      const ids = events.map((e) => e.id);
      const [moved] = ids.splice(index, 1);
      ids.splice(index + delta, 0, moved);
      await api.reorderIncidentEvents(projectId, incidentId, ids);
      await load();
    });

  const copyMarkdown = () =>
    run(async () => {
      await navigator.clipboard.writeText(await api.incidentMarkdown(projectId, incidentId));
    }, "Copied as Markdown: paste it into your postmortem doc or ticket.");

  const downloadMarkdown = () =>
    run(async () => {
      const blob = new Blob([await api.incidentMarkdown(projectId, incidentId)], { type: "text/markdown" });
      const url = URL.createObjectURL(blob);
      Object.assign(document.createElement("a"), { href: url, download: `incident-${incidentId.slice(0, 8)}.md` }).click();
      URL.revokeObjectURL(url);
    });

  return (
    <div className="stack">
      <Link to=".." relative="path" className="small">
        ← All incidents
      </Link>

      <section className="card stack">
        <div className="card-header">
          <div className="grow">
            <h2 style={{ fontSize: "1.25rem" }}>
              <Redacted text={incident.title} />
            </h2>
            <p className="hint">
              Opened {new Date(incident.created_at).toLocaleString()}
              {incident.resolved_at && ` · resolved ${new Date(incident.resolved_at).toLocaleString()}`}
            </p>
          </div>
          <span className={`badge ${incident.status === "resolved" ? "ok" : "warn"}`}>{incident.status}</span>
        </div>
        {incident.resolve_hint && (
          <Alert kind="notice">
            <span className="row spread" style={{ gap: "0.6rem" }}>
              <span>{incident.resolve_hint}</span>
              {canEdit && (
                <button onClick={() => patch({ status: "resolved" })}>
                  <CheckCircle2 size={15} /> Resolve
                </button>
              )}
            </span>
          </Alert>
        )}
        {incident.links && incident.links.length > 0 && (
          <p className="hint">
            Linked to{" "}
            {incident.links.map((l, i) => (
              <span key={`${l.kind}:${l.ref_id}`}>
                {i > 0 && ", "}
                {l.kind === "debug_run" ? (
                  <Link to={`../debug?run=${l.ref_id}`}>a debug analysis</Link>
                ) : l.kind === "chat_message" ? "a Chat answer" : l.kind === "fix" ? "a fix pull request" : `CI run ${l.ref_id}`}
              </span>
            ))}
            . Linked fixes add events here by themselves.
          </p>
        )}
        <div className="row">
          {canEdit && (
            <>
              <button className={incident.status === "open" ? "" : "secondary"} onClick={() => patch({ status: incident.status === "open" ? "resolved" : "open" })}>
                {incident.status === "open" ? <CheckCircle2 size={15} /> : <RotateCcw size={15} />}
                {incident.status === "open" ? "Mark resolved" : "Reopen"}
              </button>
              <select aria-label="Severity" value={incident.severity ?? ""} onChange={(e) => patch({ severity: (e.target.value || null) as Incident["severity"] })} style={{ width: "auto", flex: "none" }}>
                <option value="">No severity</option>
                {SEVERITIES.map((s) => (
                  <option key={s} value={s}>
                    {s[0].toUpperCase() + s.slice(1)}
                  </option>
                ))}
              </select>
              <button className="secondary" onClick={() => setRegenDocs(regenDocs ? null : incident.document_ids)} disabled={building}>
                <RefreshCw size={15} /> Rebuild timeline
              </button>
            </>
          )}
          {postmortemId ? (
            <Link to={`/projects/${projectId}/postmortems/${postmortemId}`} className="button-link secondary">
              <BookOpenCheck size={15} /> Open postmortem
            </Link>
          ) : (
            canEdit &&
            postmortemId === null && (
              <button
                className="secondary"
                disabled={building}
                title={building ? "Wait for the timeline to finish" : "Drafts a postmortem from this timeline"}
                onClick={() =>
                  run(async () => {
                    const pm = await api.createPostmortem(projectId, { incident_id: incidentId });
                    navigate(`/projects/${projectId}/postmortems/${pm.id}`);
                  })
                }
              >
                <BookOpenCheck size={15} /> Write postmortem
              </button>
            )
          )}
          <button className="secondary" onClick={copyMarkdown}>
            <ClipboardCopy size={15} /> Copy as Markdown
          </button>
          <button className="secondary" onClick={downloadMarkdown}>
            <Download size={15} /> .md
          </button>
          {(role === "admin" || incident.created_by === user?.id) && (
            <button
              className="ghost danger"
              onClick={() =>
                window.confirm("Delete this incident and its timeline?") &&
                run(async () => {
                  await api.deleteIncident(projectId, incidentId);
                  navigate("..", { relative: "path" });
                })
              }
            >
              <Trash2 size={15} /> Delete
            </button>
          )}
        </div>
        {regenDocs && (
          <div className="stack">
            <p className="hint">Rebuild from these documents. Events you added or edited by hand are kept.</p>
            <DocumentPicker documents={documents} selected={regenDocs} onChange={setRegenDocs} />
            <div>
              <button
                disabled={!regenDocs.length}
                onClick={() =>
                  run(async () => {
                    const updated = await api.regenerateIncident(projectId, incidentId, regenDocs);
                    setIncident((i) => (i ? { ...i, ...updated } : i));
                    setRegenDocs(null);
                  })
                }
              >
                Rebuild
              </button>
            </div>
          </div>
        )}
        {message && <Alert kind="success">{message}</Alert>}
        {error && <Alert kind="error">{error}</Alert>}
      </section>

      {building && (
        <section className="card stack">
          <span className="row">
            <Loader2 size={16} className="spin" /> Building the timeline: reading passage {Math.min(incident.progress + 1, incident.total)} of {incident.total}
          </span>
          <div className="progress">
            <span style={{ width: `${incident.total ? (incident.progress / incident.total) * 100 : 0}%` }} />
          </div>
          <span className="hint">Each passage takes a few seconds on a local model. You can leave this page.</span>
        </section>
      )}
      {incident.generation_status === "error" && <Alert kind="error">Building the timeline failed. Try rebuilding it.</Alert>}

      <section className="card stack">
        <div className="card-header">
          <h2>Summary</h2>
          {canEdit && summary === null && (
            <button className="ghost sm" onClick={() => setSummary(incident.summary ?? "")}>
              <Pencil size={14} /> Edit
            </button>
          )}
        </div>
        {summary !== null ? (
          <form
            className="stack"
            onSubmit={(e) => {
              e.preventDefault();
              patch({ summary }).then(() => setSummary(null));
            }}
          >
            <textarea rows={4} maxLength={2000} value={summary} onChange={(e) => setSummary(e.target.value)} />
            <div className="row">
              <button type="submit" className="sm">
                Save
              </button>
              <button type="button" className="ghost sm" onClick={() => setSummary(null)}>
                Cancel
              </button>
            </div>
          </form>
        ) : incident.summary ? (
          <p>
            <Redacted text={incident.summary} />
          </p>
        ) : (
          <p className="hint">{building ? "Written once the timeline is built." : "No summary yet."}</p>
        )}
      </section>

      <section className="card stack">
        <div>
          <h2>Timeline</h2>
          <p className="hint">In the order things happened in the sources. Every extracted event quotes its source.</p>
        </div>
        {events.length === 0 ? (
          <p className="hint">{building ? "Events appear when the build finishes." : "No events yet. Add one below or rebuild from documents."}</p>
        ) : (
          <ol className="timeline">
            {events.map((e, i) => {
              const t = typeOf(e.event_type);
              const Icon = t.icon;
              return (
                <li key={e.id} className={`timeline-item type-${e.event_type}`}>
                  <span className="timeline-dot">
                    <Icon size={14} />
                  </span>
                  {editing === e.id ? (
                    <EventForm
                      initial={{ time_text: e.time_text ?? "", actor: e.actor ?? "", event_type: e.event_type, description: e.description }}
                      submitLabel="Save"
                      onCancel={() => setEditing(null)}
                      onSave={(v) =>
                        run(async () => {
                          await api.editIncidentEvent(projectId, incidentId, e.id, v);
                          setEditing(null);
                          await load();
                        })
                      }
                    />
                  ) : (
                    <div className="timeline-body">
                      <div className="row" style={{ gap: "0.4rem" }}>
                        {e.time_text && <code className="time">{e.time_text}</code>}
                        <span className="badge">{t.label}</span>
                        {e.actor && (
                          <strong className="small">
                            <Redacted text={e.actor} />
                          </strong>
                        )}
                        {e.source === "manual" && <span className="badge">added by hand</span>}
                        {e.source === "system" && (
                          <span className="badge accent" title="Added by DevLens from a linked debug run, fix or CI run">from DevLens</span>
                        )}
                        {canEdit && (
                          <span className="timeline-actions">
                            <button className="icon-btn" aria-label="Move up" disabled={i === 0} onClick={() => move(i, -1)}>
                              <ArrowUp size={14} />
                            </button>
                            <button className="icon-btn" aria-label="Move down" disabled={i === events.length - 1} onClick={() => move(i, 1)}>
                              <ArrowDown size={14} />
                            </button>
                            <button className="icon-btn" aria-label="Edit event" onClick={() => setEditing(e.id)}>
                              <Pencil size={14} />
                            </button>
                            <button
                              className="icon-btn danger"
                              aria-label="Delete event"
                              onClick={() => run(async () => { await api.deleteIncidentEvent(projectId, incidentId, e.id); await load(); })}
                            >
                              <Trash2 size={14} />
                            </button>
                          </span>
                        )}
                      </div>
                      <p>
                        <Redacted text={e.description} />
                      </p>
                      {e.excerpt && (
                        <button className="link small" onClick={() => setOpen(open === e.id ? null : e.id)}>
                          {open === e.id ? "Hide source" : `Source: ${titles.get(e.document_id ?? "") ?? "document"}`}
                        </button>
                      )}
                      {open === e.id && e.excerpt && (
                        <blockquote>
                          <Redacted text={e.excerpt} />
                        </blockquote>
                      )}
                    </div>
                  )}
                </li>
              );
            })}
          </ol>
        )}
        {canEdit && (
          <div className="stack" style={{ gap: "0.4rem" }}>
            <strong className="small">Add an event</strong>
            <EventForm
              initial={EMPTY_EVENT}
              submitLabel="Add event"
              onSave={(v) => run(async () => { await api.addIncidentEvent(projectId, incidentId, v); await load(); })}
            />
          </div>
        )}
      </section>
    </div>
  );
}

export default function IncidentsPanel({ projectId, role }: { projectId: string; role: Role }) {
  const { incidentId } = useParams();
  return incidentId ? (
    <IncidentDetail key={incidentId} projectId={projectId} incidentId={incidentId} role={role} />
  ) : (
    <IncidentList projectId={projectId} role={role} />
  );
}
