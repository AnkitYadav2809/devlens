import {
  AlertTriangle, AtSign, BookOpenCheck, Bug, CalendarClock, Check, CheckCircle2, CircleDot, Clock, Flag, GitPullRequest,
  Columns3, ListPlus, Loader2, Pencil, Play, Plus, Repeat, RotateCcw, Search, Send, Sparkles, Undo2, X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";

import {
  api, atLeast, type Role, type TaskActionKind, type TaskEvent, type TaskStatus, type TeamMember, type TeamTask,
} from "../api";
import { Dialog, DialogHeader } from "./Dialog";
import TaskBoard from "./TaskBoard";
import Redacted from "./Redacted";
import { addDays, iso, nextWeekday, parseQuick, similarity, titleFromMessage } from "../taskSmart";
import { Alert, Avatar } from "./ui";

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

const TEMPLATES: { key: string; label: string; icon: typeof Bug; hue: number; prefix: string; details: string; priority?: TeamTask["priority"] }[] = [
  { key: "bug", label: "Bug fix", icon: Bug, hue: 350, prefix: "Fix: ", priority: "high",
    details: "What's broken:\n\nSteps to reproduce:\n1. \n\nDone when:\n- [ ] Fix merged\n- [ ] Test covers it" },
  { key: "investigate", label: "Investigate", icon: Search, hue: 215, prefix: "Investigate: ",
    details: "Symptoms:\n\nWhere to look:\n- \n\nDone when: root cause found and written up here." },
  { key: "postmortem", label: "Postmortem", icon: BookOpenCheck, hue: 262, prefix: "Postmortem: ",
    details: "- [ ] Timeline\n- [ ] Root cause\n- [ ] What went well / badly\n- [ ] Follow-up actions" },
  { key: "review", label: "Code review", icon: GitPullRequest, hue: 160, prefix: "Review: ",
    details: "Link:\n\nFocus on:\n- " },
  { key: "followup", label: "Follow-up", icon: Repeat, hue: 38, prefix: "Follow up: ", details: "" },
];

/** Due-date shortcuts, worked out from today. */
function dueShortcuts() {
  const now = new Date();
  const friday = nextWeekday(addDays(now, -1), 5);
  return [
    { label: "Today", value: iso(now) },
    { label: "Tomorrow", value: iso(addDays(now, 1)) },
    { label: iso(friday) === iso(now) ? "Today (Fri)" : "Friday", value: iso(friday) },
    { label: "Next Monday", value: iso(nextWeekday(now, 1, now.getDay() === 0)) },
  ];
}

function prettyDay(value: string) {
  return new Date(`${value}T00:00:00`).toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
}

export function NewTaskDialog({ projectId, role, me, members, title = "", source, onClose, onCreated }: {
  projectId: string; role: Role; me: string; members: TeamMember[]; title?: string;
  /** Made from a team message: `title` is then that message's text. */
  source?: { kind: string; id: string }; onClose: () => void; onCreated?: (t: TeamTask) => void;
}) {
  const people = assignable(members, role);
  const fromMessage = Boolean(source) && title.length > 0;
  const [text, setText] = useState(() => (fromMessage ? titleFromMessage(title) : title).slice(0, 300));
  const [details, setDetails] = useState(() => (fromMessage ? `From the team chat:\n> ${title.replace(/\n/g, "\n> ")}` : ""));
  const [who, setWho] = useState(me);
  const [due, setDue] = useState("");
  const [priority, setPriority] = useState<TeamTask["priority"]>("normal");
  // Fields set by hand aren't overwritten by what's read from the title.
  const [touched, setTouched] = useState<{ who?: boolean; due?: boolean; priority?: boolean }>({});
  const [template, setTemplate] = useState<string | null>(null);
  const [load, setLoad] = useState<Record<string, number>>({});
  const [open, setOpen] = useState<TeamTask[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Who's already busy, and what's already being worked on.
  useEffect(() => {
    api.tasks(projectId, "all").then((r) => {
      setOpen(r.items);
      const counts: Record<string, number> = {};
      r.items.forEach((t) => { if (t.assignee_id) counts[t.assignee_id] = (counts[t.assignee_id] ?? 0) + 1; });
      setLoad(counts);
    }, () => {});
  }, [projectId]);

  const parsed = useMemo(() => parseQuick(text, people), [text, people]);
  useEffect(() => {
    if (parsed.assigneeId && !touched.who) setWho(parsed.assigneeId);
    if (parsed.due && !touched.due) setDue(parsed.due);
    if (parsed.priority && !touched.priority) setPriority(parsed.priority);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [parsed.assigneeId, parsed.due, parsed.priority]);

  const finalTitle = parsed.title;
  const similar = useMemo(() => finalTitle.length < 8 ? [] :
    open.map((t) => ({ t, score: similarity(finalTitle, t.title) })).filter((x) => x.score >= 0.45)
      .sort((x, y) => y.score - x.score).slice(0, 2).map((x) => x.t), [finalTitle, open]);
  const assignee = people.find((p) => p.id === who);

  const applyTemplate = (key: string) => {
    const t = TEMPLATES.find((x) => x.key === key)!;
    const prev = TEMPLATES.find((x) => x.key === template);
    setTemplate(key);
    setText((cur) => t.prefix + (prev && cur.startsWith(prev.prefix) ? cur.slice(prev.prefix.length) : cur));
    if (!details.trim() || TEMPLATES.some((x) => x.details === details)) setDetails(t.details);
    if (t.priority && !touched.priority) setPriority(t.priority);
  };

  const save = async () => {
    if (finalTitle.length < 3 || busy) return;
    setBusy(true);
    setError(null);
    try {
      const t = await api.createTask(projectId, {
        title: finalTitle, description: details.trim() || null, assignee_id: who, due_date: due || null, priority,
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
      <div className="nt" onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); save(); } }}>
        <header className="nt-head">
          <span className="nt-icon"><ListPlus size={20} /></span>
          <div className="grow">
            <h2>New task</h2>
            <p className="hint">{fromMessage ? "From a team message. " : ""}They're notified, and you sign it off when they say it's done.</p>
          </div>
          <button type="button" className="icon-btn" aria-label="Close" onClick={onClose}><X size={18} /></button>
        </header>

        <div className="nt-templates" role="group" aria-label="Templates">
          {TEMPLATES.map(({ key, label, icon: Icon, hue }) => (
            <button key={key} type="button" className={`nt-template ${template === key ? "on" : ""}`} style={{ ["--hue" as string]: hue }}
              onClick={() => applyTemplate(key)}>
              <Icon size={14} /> {label}
            </button>
          ))}
        </div>

        <div className="nt-title">
          <input autoFocus value={text} maxLength={300} onChange={(e) => setText(e.target.value)}
            placeholder="What needs doing? Try: Fix flaky login test @name friday !high" />
          <div className="nt-detected" aria-live="polite">
            {parsed.assigneeText && assignee && <span className="nt-chip who"><AtSign size={12} /> {assignee.name}</span>}
            {parsed.dueText && parsed.due && <span className="nt-chip due"><CalendarClock size={12} /> {prettyDay(parsed.due)}</span>}
            {parsed.priorityText && parsed.priority && <span className={`nt-chip pr-${parsed.priority}`}><Flag size={12} /> {parsed.priority}</span>}
            {(parsed.assigneeText || parsed.dueText || parsed.priorityText)
              ? <span className="hint">Saved as “{finalTitle || "…"}”</span>
              : <span className="hint"><Sparkles size={12} /> Type @name, a day like “friday” or “in 3 days”, and !high: they're filled in for you.</span>}
          </div>
        </div>

        {similar.length > 0 && (
          <div className="nt-similar">
            <AlertTriangle size={15} />
            <div>
              <strong>Looks like this is already open</strong>
              {similar.map((t) => <span key={t.id}>“{t.title}” · {t.assignee ?? "nobody"} · {STATUS[t.status]}</span>)}
            </div>
          </div>
        )}

        <div className="nt-section">
          <span className="nt-label">Assign to</span>
          <div className="nt-people">
            {people.map((m) => (
              <button key={m.id} type="button" className={`nt-person ${who === m.id ? "on" : ""}`}
                onClick={() => { setWho(m.id); setTouched((t) => ({ ...t, who: true })); }}>
                <Avatar label={m.name} small />
                <span className="nt-person-text">
                  <strong>{m.id === me ? "Me" : m.name}</strong>
                  <span>{load[m.id] ? `${load[m.id]} open` : "free"}{m.role === "admin" ? " · admin" : ""}</span>
                </span>
                {who === m.id && <Check size={14} className="nt-person-check" />}
              </button>
            ))}
          </div>
          {role !== "admin" && <span className="hint">Members can't assign work to admins, so they aren't listed.</span>}
        </div>

        <div className="nt-row">
          <div className="nt-section">
            <span className="nt-label">Due</span>
            <div className="nt-due">
              {dueShortcuts().map((d) => (
                <button key={d.label} type="button" className={`nt-pill ${due === d.value ? "on" : ""}`}
                  onClick={() => { setDue(due === d.value ? "" : d.value); setTouched((t) => ({ ...t, due: true })); }}>
                  {d.label}
                </button>
              ))}
              <input type="date" min={today()} value={due} aria-label="Pick a date"
                onChange={(e) => { setDue(e.target.value); setTouched((t) => ({ ...t, due: true })); }} />
            </div>
          </div>
          <div className="nt-section">
            <span className="nt-label">Priority</span>
            <div className="nt-priority" role="radiogroup" aria-label="Priority">
              {(["low", "normal", "high"] as const).map((p) => (
                <button key={p} type="button" role="radio" aria-checked={priority === p} className={`pr-${p} ${priority === p ? "on" : ""}`}
                  onClick={() => { setPriority(p); setTouched((t) => ({ ...t, priority: true })); }}>
                  <Flag size={13} /> {p[0].toUpperCase() + p.slice(1)}
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="nt-section">
          <span className="nt-label">Details <span className="hint">optional</span></span>
          <textarea rows={4} value={details} maxLength={4000} onChange={(e) => setDetails(e.target.value)}
            placeholder="Context, links, and what done looks like" />
        </div>

        {error && <Alert kind="error">{error}</Alert>}

        <footer className="nt-foot">
          <span className="nt-summary">
            {assignee && <Avatar label={assignee.name} small />}
            <span>
              <strong>{assignee ? (assignee.id === me ? "You" : assignee.name) : "Someone"}</strong>
              {due ? ` · due ${prettyDay(due)}` : " · no due date"}
              {priority !== "normal" && ` · ${priority} priority`}
            </span>
          </span>
          <span className="hint nt-kbd">Ctrl + Enter</span>
          <button type="button" className="ghost" onClick={onClose}>Cancel</button>
          <button type="button" onClick={save} disabled={busy || finalTitle.length < 3}>
            {busy ? <Loader2 size={14} className="spin" /> : <Plus size={14} />} Create task
          </button>
        </footer>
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
  const [board, setBoard] = useState(false);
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
        <span className="row" style={{ gap: "0.35rem" }}>
          <button className="secondary small" onClick={() => setBoard(true)} title="Board and calendar"><Columns3 size={13} /> Board</button>
          {canCreate && <button className="small" onClick={() => setAdding(true)}><Plus size={13} /> New</button>}
        </span>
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
              <button className={`task-row s-${t.status} ${t.overdue ? "overdue" : ""}`} onClick={() => onOpen(t.id)}>
                {t.assignee && <Avatar label={t.assignee} small />}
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
      {board && <TaskBoard projectId={projectId} role={role} me={me} members={members} version={version}
        onOpen={onOpen} onClose={() => setBoard(false)} />}
      <p className="hint task-legend"><CircleDot size={11} /> The assignee marks it done; whoever set it approves.</p>
    </aside>
  );
}
