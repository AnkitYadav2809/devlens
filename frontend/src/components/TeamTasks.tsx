import {
  AlertTriangle, CalendarClock, Check, CheckCircle2, CircleDot, Clock, Flag, Loader2, Pencil, Play, Plus, RotateCcw,
  Send, Undo2, X,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import {
  api, atLeast, type Role, type TaskActionKind, type TaskEvent, type TaskStatus, type TeamMember, type TeamTask,
} from "../api";
import { Dialog, DialogHeader } from "./Dialog";
import Redacted from "./Redacted";
import { Alert } from "./ui";

type Scope = "mine" | "review" | "created" | "all";

export const STATUS: Record<TaskStatus, string> = {
  open: "To do", in_progress: "In progress", in_review: "In review", done: "Done", cancelled: "Cancelled",
};

function today() {
  const d = new Date();
  return new Date(d.getTime() - d.getTimezoneOffset() * 60_000).toISOString().slice(0, 10);
}

function day(iso: string | null) {
  if (!iso) return "";
  return new Date(`${iso}T00:00:00`).toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" });
}

function when(iso: string | null) {
  return iso ? new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "";
}

export function StatusChip({ status }: { status: TaskStatus }) {
  return <span className={`task-status s-${status}`}>{STATUS[status]}</span>;
}

/** Who a person can give a task to: members can't assign to admins, nobody to viewers. */
function assignable(members: TeamMember[], role: Role) {
  return members.filter((m) => !m.agent && (m.role === "member" || (m.role === "admin" && role === "admin")));
}

export function NewTaskDialog({ projectId, role, me, members, title = "", source, onClose, onCreated }: {
  projectId: string; role: Role; me: string; members: TeamMember[]; title?: string;
  source?: { kind: string; id: string }; onClose: () => void; onCreated?: (t: TeamTask) => void;
}) {
  const people = assignable(members, role);
  const [what, setWhat] = useState(title.slice(0, 300));
  const [details, setDetails] = useState("");
  const [who, setWho] = useState(me);
  const [due, setDue] = useState("");
  const [priority, setPriority] = useState<TeamTask["priority"]>("normal");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      const t = await api.createTask(projectId, {
        title: what.trim(), description: details.trim() || null, assignee_id: who, due_date: due || null, priority,
        source_kind: source?.kind, source_id: source?.id,
      });
      onCreated?.(t);
      onClose();
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  };
  return (
    <Dialog label="New task" onClose={onClose}>
      <DialogHeader title="New task" subtitle="They'll be notified. You (or an admin) sign it off when they say it's done."
        onClose={onClose} />
      <div className="stack task-form">
        <label>
          What needs doing
          <input autoFocus value={what} maxLength={300} onChange={(e) => setWhat(e.target.value)}
            placeholder="e.g. Fix the flaky checkout test" />
        </label>
        <label>
          Details <span className="hint">(optional)</span>
          <textarea rows={3} value={details} maxLength={4000} onChange={(e) => setDetails(e.target.value)}
            placeholder="Context, links, what done looks like" />
        </label>
        <div className="task-form-row">
          <label>
            Assign to
            <select value={who} onChange={(e) => setWho(e.target.value)}>
              {people.map((m) => (
                <option key={m.id} value={m.id}>{m.id === me ? `${m.name} (you)` : m.name}{m.role === "admin" ? " · admin" : ""}</option>
              ))}
            </select>
          </label>
          <label>
            Due
            <input type="date" min={today()} value={due} onChange={(e) => setDue(e.target.value)} />
          </label>
          <label>
            Priority
            <select value={priority} onChange={(e) => setPriority(e.target.value as TeamTask["priority"])}>
              <option value="low">Low</option>
              <option value="normal">Normal</option>
              <option value="high">High</option>
            </select>
          </label>
        </div>
        {role !== "admin" && <p className="hint">Admins aren't listed: members can't assign them work. Ask in chat instead.</p>}
        {error && <Alert kind="error">{error}</Alert>}
      </div>
      <div className="dialog-footer">
        <div className="row">
          <button className="ghost" onClick={onClose}>Cancel</button>
          <button onClick={save} disabled={busy || what.trim().length < 3}>
            {busy ? <Loader2 size={14} className="spin" /> : <Plus size={14} />} Create task
          </button>
        </div>
      </div>
    </Dialog>
  );
}

const VERB: Record<TaskEvent["kind"], string> = {
  created: "created the task", edited: "edited the task", reassigned: "reassigned it", due_changed: "changed the due date",
  start: "started working on it", submit: "marked it done and sent it for review", approve: "approved it",
  request_changes: "sent it back", complete: "marked it done", cancel: "cancelled it", reopen: "reopened it",
  request_extension: "asked for more time", approve_extension: "gave more time", decline_extension: "declined more time",
  comment: "posted an update",
};

function eventDetail(e: TaskEvent, names: Record<string, string>) {
  const d = e.data ?? {};
  if (e.kind === "reassigned") return `to ${names[d.to ?? ""] ?? "someone"}`;
  if (e.kind === "due_changed") return d.to ? `to ${day(d.to)}` : "(removed)";
  if (e.kind === "request_extension") return `until ${day(d.to)}`;
  if (e.kind === "approve_extension") return `now due ${day(d.to)}`;
  if (e.kind === "created" && d.due_date) return `due ${day(d.due_date)}`;
  return "";
}

type Pending = { action: TaskActionKind; label: string; needsNote: boolean; needsDate?: boolean; placeholder: string };

const ASK: Partial<Record<TaskActionKind, Pending>> = {
  submit: { action: "submit", label: "Send for review", needsNote: false, placeholder: "What you did, how to check it (optional)" },
  request_changes: { action: "request_changes", label: "Send back", needsNote: true, placeholder: "What still needs doing" },
  request_extension: { action: "request_extension", label: "Ask for more time", needsNote: true, needsDate: true,
    placeholder: "Why you need more time" },
  cancel: { action: "cancel", label: "Cancel task", needsNote: false, placeholder: "Why (optional)" },
  decline_extension: { action: "decline_extension", label: "Decline", needsNote: false, placeholder: "Why (optional)" },
};

export function TaskDialog({ projectId, taskId, role, me, members, version, onClose }: {
  projectId: string; taskId: string; role: Role; me: string; members: TeamMember[]; version: number; onClose: () => void;
}) {
  const [task, setTask] = useState<(TeamTask & { events: TaskEvent[] }) | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<Pending | null>(null);
  const [note, setNote] = useState("");
  const [date, setDate] = useState("");
  const [update, setUpdate] = useState("");
  const [editing, setEditing] = useState(false);
  const names = Object.fromEntries(members.map((m) => [m.id, m.name]));

  const load = useCallback(() => {
    api.task(projectId, taskId).then(setTask, (e) => setError((e as Error).message));
  }, [projectId, taskId]);
  useEffect(load, [load, version]);

  const run = async (action: TaskActionKind, text?: string, due?: string) => {
    setBusy(true);
    setError(null);
    try {
      await api.taskAction(projectId, taskId, action, text, due);
      setPending(null);
      setNote("");
      setDate("");
      if (action === "comment") setUpdate("");
      load();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  if (!task) {
    return (
      <Dialog label="Task" onClose={onClose}>
        <DialogHeader title="Task" onClose={onClose} />
        {error ? <Alert kind="error">{error}</Alert> : <p className="hint"><Loader2 size={14} className="spin" /> Loading…</p>}
      </Dialog>
    );
  }

  const can = new Set(task.can ?? []);
  const isAssignee = task.assignee_id === me;
  const reviewer = task.creator && task.created_by !== task.assignee_id ? task.creator : "an admin";
  const position =
    task.status === "in_review" && isAssignee ? `Waiting for ${reviewer} to review it.`
    : task.status === "in_review" && can.has("approve") ? `${task.assignee ?? "The assignee"} says it's done. Approve it, or send it back with what's missing.`
    : task.extension && isAssignee ? `You asked for more time. Waiting for ${reviewer}.`
    : isAssignee && can.has("submit") ? `When it's done, send it for review: ${reviewer} signs it off.`
    : !can.has("edit") && task.status !== "done" && task.status !== "cancelled" && !isAssignee
      ? `Only ${task.creator ?? "whoever set it"} or an admin can change or close this task.` : null;

  return (
    <Dialog label={task.title} onClose={onClose}>
      <DialogHeader title={task.title} onClose={onClose} subtitle={
        <span className="row" style={{ gap: "0.4rem" }}>
          <StatusChip status={task.status} />
          {task.priority !== "normal" && <span className={`task-priority p-${task.priority}`}><Flag size={11} /> {task.priority}</span>}
          {task.overdue && <span className="task-overdue"><AlertTriangle size={12} /> Overdue</span>}
        </span>
      } />
      <div className="task-dialog stack">
        {editing ? (
          <EditTask projectId={projectId} task={task} role={role} me={me} members={members}
            onDone={() => { setEditing(false); load(); }} />
        ) : (
          <>
            <dl className="task-meta">
              <div><dt>Assigned to</dt><dd>{task.assignee ?? "Nobody"}{isAssignee && " (you)"}</dd></div>
              <div><dt>Set by</dt><dd>{task.creator ?? "DevLens"}{task.created_by === me && " (you)"}</dd></div>
              <div><dt>Due</dt><dd className={task.overdue ? "danger-text" : ""}>{task.due_date ? day(task.due_date) : "No date"}</dd></div>
              <div><dt>Created</dt><dd>{when(task.created_at)}</dd></div>
            </dl>
            {task.description && <p className="task-description"><Redacted text={task.description} /></p>}
          </>
        )}

        {task.extension && (
          <div className="task-extension">
            <CalendarClock size={16} />
            <div className="grow">
              <strong>{isAssignee ? "You" : task.assignee} asked for more time, until {day(task.extension.due_date)}</strong>
              <p><Redacted text={task.extension.reason} /></p>
            </div>
            {can.has("approve_extension") && (
              <span className="row" style={{ gap: "0.4rem" }}>
                <button className="ghost" disabled={busy} onClick={() => setPending(ASK.decline_extension!)}>Decline</button>
                <button disabled={busy} onClick={() => run("approve_extension")}><Check size={14} /> Give more time</button>
              </span>
            )}
          </div>
        )}

        {position && <p className="hint task-position">{position}</p>}
        {error && <Alert kind="error">{error}</Alert>}

        {pending ? (
          <div className="task-ask stack">
            <strong>{pending.label}</strong>
            {pending.needsDate && (
              <label>
                New due date
                <input type="date" min={task.due_date && task.due_date > today() ? task.due_date : today()} value={date}
                  onChange={(e) => setDate(e.target.value)} />
              </label>
            )}
            <textarea autoFocus rows={3} value={note} maxLength={2000} placeholder={pending.placeholder}
              onChange={(e) => setNote(e.target.value)} />
            <div className="row spread">
              <button className="ghost" onClick={() => setPending(null)}>Back</button>
              <button disabled={busy || (pending.needsNote && !note.trim()) || (pending.needsDate && !date)}
                onClick={() => run(pending.action, note, date)}>
                {busy ? <Loader2 size={14} className="spin" /> : <Send size={14} />} {pending.label}
              </button>
            </div>
          </div>
        ) : !editing && (
          <div className="task-actions">
            {can.has("start") && <button className="secondary" disabled={busy} onClick={() => run("start")}><Play size={14} /> Start working</button>}
            {can.has("submit") && <button disabled={busy} onClick={() => setPending(ASK.submit!)}><CheckCircle2 size={14} /> Mark done: send for review</button>}
            {can.has("approve") && <button disabled={busy} onClick={() => run("approve")}><Check size={14} /> Approve</button>}
            {can.has("request_changes") && <button className="secondary" disabled={busy} onClick={() => setPending(ASK.request_changes!)}><Undo2 size={14} /> Send back</button>}
            {can.has("complete") && <button className={can.has("approve") ? "secondary" : ""} disabled={busy} onClick={() => run("complete")}><CheckCircle2 size={14} /> Mark done</button>}
            {can.has("request_extension") && task.due_date && <button className="secondary" disabled={busy} onClick={() => setPending(ASK.request_extension!)}><Clock size={14} /> Ask for more time</button>}
            {can.has("reopen") && <button className="secondary" disabled={busy} onClick={() => run("reopen")}><RotateCcw size={14} /> Reopen</button>}
            {can.has("edit") && <button className="ghost" disabled={busy} onClick={() => setEditing(true)}><Pencil size={14} /> Edit</button>}
            {can.has("cancel") && <button className="ghost danger" disabled={busy} onClick={() => setPending(ASK.cancel!)}><X size={14} /> Cancel task</button>}
          </div>
        )}

        <section className="task-history">
          <h3>History and updates</h3>
          <ol>
            {task.events.map((e) => (
              <li key={e.id} className={e.kind === "comment" ? "comment" : ""}>
                <span className="task-history-head">
                  <strong>{e.user_id === me ? "You" : e.who}</strong> {VERB[e.kind] ?? e.kind} {eventDetail(e, names)}
                  <span className="hint"> · {when(e.created_at)}</span>
                </span>
                {e.note && <p><Redacted text={e.note} /></p>}
              </li>
            ))}
          </ol>
          {can.has("comment") && (
            <div className="task-update">
              <textarea rows={2} value={update} maxLength={2000} onChange={(e) => setUpdate(e.target.value)}
                placeholder={isAssignee ? "Report progress, a blocker, a question…" : "Post an update or a question"} />
              <button disabled={busy || !update.trim()} onClick={() => run("comment", update)}><Send size={14} /> Post</button>
            </div>
          )}
        </section>
      </div>
    </Dialog>
  );
}

function EditTask({ projectId, task, role, me, members, onDone }: {
  projectId: string; task: TeamTask; role: Role; me: string; members: TeamMember[]; onDone: () => void;
}) {
  const people = assignable(members, role);
  const [title, setTitle] = useState(task.title);
  const [details, setDetails] = useState(task.description ?? "");
  const [who, setWho] = useState(task.assignee_id ?? me);
  const [due, setDue] = useState(task.due_date ?? "");
  const [priority, setPriority] = useState(task.priority);
  const [error, setError] = useState<string | null>(null);
  const save = async () => {
    try {
      await api.updateTask(projectId, task.id, {
        title, description: details, priority, assignee_id: who !== task.assignee_id ? who : undefined,
        ...(due ? { due_date: due } : { clear_due: !!task.due_date }),
      });
      onDone();
    } catch (err) {
      setError((err as Error).message);
    }
  };
  return (
    <div className="stack task-form">
      <label>What needs doing<input value={title} maxLength={300} onChange={(e) => setTitle(e.target.value)} /></label>
      <label>Details<textarea rows={3} value={details} maxLength={4000} onChange={(e) => setDetails(e.target.value)} /></label>
      <div className="task-form-row">
        <label>
          Assign to
          <select value={who} onChange={(e) => setWho(e.target.value)}>
            {people.map((m) => <option key={m.id} value={m.id}>{m.id === me ? `${m.name} (you)` : m.name}</option>)}
            {task.assignee_id && !people.some((m) => m.id === task.assignee_id) && (
              <option value={task.assignee_id}>{task.assignee}</option>
            )}
          </select>
        </label>
        <label>Due<input type="date" value={due} onChange={(e) => setDue(e.target.value)} /></label>
        <label>
          Priority
          <select value={priority} onChange={(e) => setPriority(e.target.value as TeamTask["priority"])}>
            <option value="low">Low</option><option value="normal">Normal</option><option value="high">High</option>
          </select>
        </label>
      </div>
      {error && <Alert kind="error">{error}</Alert>}
      <div className="row spread">
        <button className="ghost" onClick={onDone}>Cancel</button>
        <button onClick={save} disabled={title.trim().length < 3}><Check size={14} /> Save</button>
      </div>
    </div>
  );
}

/** The Tasks column: yours, what waits for your review, what you handed out, everything. */
export default function TeamTasks({ projectId, role, me, members, version, onOpen }: {
  projectId: string; role: Role; me: string; members: TeamMember[]; version: number; onOpen: (id: string) => void;
}) {
  const [scope, setScope] = useState<Scope>("mine");
  const [closed, setClosed] = useState(false);
  const [tasks, setTasks] = useState<TeamTask[]>([]);
  const [counts, setCounts] = useState({ mine: 0, review: 0 });
  const [adding, setAdding] = useState(false);
  const canCreate = atLeast(role, "member");

  const load = useCallback(() => {
    api.tasks(projectId, scope, closed).then((r) => {
      setTasks(r.items);
      setCounts(r.counts);
    }, () => {});
  }, [projectId, scope, closed]);
  useEffect(load, [load, version]);

  const empty: Record<Scope, string> = {
    mine: closed ? "Nothing finished yet." : "Nothing on your plate.",
    review: "Nothing waiting for your review.",
    created: closed ? "None of yours finished yet." : "You haven't handed anything out.",
    all: closed ? "No finished tasks." : "No open tasks.",
  };

  return (
    <aside className="team-tasks stack">
      <div className="row spread">
        <h3>Tasks</h3>
        {canCreate && <button className="secondary small" onClick={() => setAdding(true)}><Plus size={13} /> New</button>}
      </div>
      <div className="task-tabs" role="tablist">
        <button role="tab" aria-selected={scope === "mine"} className={scope === "mine" ? "on" : ""} onClick={() => setScope("mine")}>
          Mine {counts.mine > 0 && <span className="count">{counts.mine}</span>}
        </button>
        {(role === "admin" || counts.review > 0 || scope === "review") && (
          <button role="tab" aria-selected={scope === "review"} className={scope === "review" ? "on" : ""} onClick={() => setScope("review")}>
            To review {counts.review > 0 && <span className="count attention">{counts.review}</span>}
          </button>
        )}
        {canCreate && (
          <button role="tab" aria-selected={scope === "created"} className={scope === "created" ? "on" : ""} onClick={() => setScope("created")}>
            Assigned by me
          </button>
        )}
        <button role="tab" aria-selected={scope === "all"} className={scope === "all" ? "on" : ""} onClick={() => setScope("all")}>All</button>
      </div>
      {scope !== "review" && (
        <label className="task-closed-toggle">
          <input type="checkbox" checked={closed} onChange={(e) => setClosed(e.target.checked)} /> Show finished
        </label>
      )}
      {tasks.length === 0 ? (
        <p className="hint">{empty[scope]}</p>
      ) : (
        <ul className="team-task-list">
          {tasks.map((t) => (
            <li key={t.id}>
              <button className={`task-row ${t.overdue ? "overdue" : ""}`} onClick={() => onOpen(t.id)}>
                <span className="task-row-top">
                  <StatusChip status={t.status} />
                  {t.priority === "high" && <span className="task-priority p-high"><Flag size={10} /> high</span>}
                  {t.extension && <span className="task-flag" title="Asked for more time"><CalendarClock size={12} /></span>}
                </span>
                <span className="team-task-title"><Redacted text={t.title} /></span>
                <span className="hint task-row-meta">
                  {scope !== "mine" && <>{t.assignee_id === me ? "You" : t.assignee ?? "Nobody"}</>}
                  {scope === "mine" && t.created_by !== me && t.creator && <>from {t.creator}</>}
                  {t.due_date && <> · {t.overdue ? <span className="danger-text">overdue, {day(t.due_date)}</span> : `due ${day(t.due_date)}`}</>}
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {adding && (
        <NewTaskDialog projectId={projectId} role={role} me={me} members={members} onClose={() => setAdding(false)}
          onCreated={(t) => { load(); onOpen(t.id); }} />
      )}
      <p className="hint task-legend"><CircleDot size={11} /> The assignee marks it done; whoever set it approves.</p>
    </aside>
  );
}
