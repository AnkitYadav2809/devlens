import { AlertTriangle, CalendarClock, ChevronLeft, ChevronRight, Flag } from "lucide-react";
import { useMemo, useState, type DragEvent } from "react";

import { api, type TaskActionKind, type TaskStatus, type TeamTask } from "../api";
import { STATUS, StatusChip } from "./TeamTasks";
import { Avatar, hueOf } from "./ui";

export const COLUMNS: { status: TaskStatus; hue: number; hint: string }[] = [
  { status: "open", hue: 215, hint: "Not started" },
  { status: "in_progress", hue: 170, hint: "Being worked on" },
  { status: "in_review", hue: 38, hint: "Waiting for sign-off" },
  { status: "done", hue: 150, hint: "Signed off" },
];

/** Moving a card means taking the step that leads there, if the rules allow you to. */
export function stepFor(from: TaskStatus, to: TaskStatus): TaskActionKind | null {
  if (from === to) return null;
  if (to === "in_progress") return from === "open" ? "start" : from === "in_review" ? "request_changes" : null;
  if (to === "in_review") return from === "open" || from === "in_progress" ? "submit" : null;
  if (to === "done") return from === "in_review" ? "approve" : from === "open" || from === "in_progress" ? "complete" : null;
  if (to === "open") return from === "done" || from === "cancelled" ? "reopen" : null;
  return null;
}

const WHY: Partial<Record<TaskActionKind, string>> = {
  start: "Only the person it's assigned to can start it.",
  submit: "Only the person it's assigned to can send it for review.",
  approve: "Only whoever set it, or an admin, can approve it.",
  complete: "Only whoever set it, or an admin, can mark it done. The assignee sends it for review instead.",
  request_changes: "Only whoever set it, or an admin, can send it back.",
  reopen: "Only whoever set it, or an admin, can reopen it.",
};

/** Take the workflow step a drag asks for. Returns an error to show, or null when it went through. */
export async function moveTask(projectId: string, t: TeamTask, to: TaskStatus): Promise<string | null> {
  const step = stepFor(t.status, to);
  if (!step) return t.status === to ? null : `A task can't go straight from ${STATUS[t.status]} to ${STATUS[to]}.`;
  if (!t.can?.includes(step)) return WHY[step] ?? "You can't move this task.";
  const note = step === "request_changes" ? window.prompt("What still needs doing?") : undefined;
  if (step === "request_changes" && !note) return null;
  try {
    await api.taskAction(projectId, t.id, step, note ?? undefined);
    return null;
  } catch (err) {
    return (err as Error).message;
  }
}

function shortDay(iso: string) {
  return new Date(`${iso}T00:00:00`).toLocaleDateString([], { day: "numeric", month: "short" });
}

function iso(d: Date) {
  return new Date(d.getTime() - d.getTimezoneOffset() * 60_000).toISOString().slice(0, 10);
}

function Card({ t, me, onOpen, draggable, onDragStart, onDragEnd, dragging }: {
  t: TeamTask; me: string; onOpen: (id: string) => void; draggable?: boolean;
  onDragStart?: () => void; onDragEnd?: () => void; dragging?: boolean;
}) {
  return (
    <button draggable={draggable} className={`board-card ${t.overdue ? "overdue" : ""} ${dragging ? "dragging" : ""} p-${t.priority}`}
      onDragStart={(e) => { e.dataTransfer.effectAllowed = "move"; onDragStart?.(); }} onDragEnd={onDragEnd}
      onClick={() => onOpen(t.id)}>
      <span className="board-card-title">{t.title}</span>
      {t.description && <span className="board-card-desc">{t.description}</span>}
      <span className="board-card-meta">
        {t.priority === "high" && <span className="task-priority p-high"><Flag size={11} /> High</span>}
        {t.due_date && (
          <span className={`board-due ${t.overdue ? "late" : ""}`}><CalendarClock size={12} /> {shortDay(t.due_date)}</span>
        )}
        {t.extension && <span className="board-due ext" title="Asked for more time"><AlertTriangle size={12} /> more time?</span>}
        <span className="grow" />
        {t.assignee && <span title={t.assignee_id === me ? "You" : t.assignee}><Avatar label={t.assignee} small /></span>}
      </span>
    </button>
  );
}

/** Columns by status. Drag a card to take the next step; the server decides. */
export function BoardView({ projectId, tasks, me, onOpen, onMoved, onError }: {
  projectId: string; tasks: TeamTask[]; me: string; onOpen: (id: string) => void;
  onMoved: () => void; onError: (text: string | null) => void;
}) {
  const [dragging, setDragging] = useState<string | null>(null);
  const [over, setOver] = useState<TaskStatus | null>(null);
  const [moved, setMoved] = useState<Record<string, TaskStatus>>({});
  const shown = tasks.map((t) => (moved[t.id] ? { ...t, status: moved[t.id] } : t));

  const drop = async (to: TaskStatus) => {
    setOver(null);
    const t = tasks.find((x) => x.id === dragging);
    setDragging(null);
    if (!t || t.status === to) return;
    setMoved((m) => ({ ...m, [t.id]: to }));  // move it now; the server decides
    const error = await moveTask(projectId, t, to);
    onError(error);
    setMoved((m) => { const next = { ...m }; delete next[t.id]; return next; });
    onMoved();
  };

  return (
    <div className="board-columns">
      {COLUMNS.map(({ status, hue, hint }) => {
        const cards = shown.filter((t) => t.status === status);
        return (
          <section key={status} className={`board-col ${over === status ? "over" : ""}`} style={{ ["--hue" as string]: hue }}
            onDragOver={(e: DragEvent) => { e.preventDefault(); setOver(status); }}
            onDragLeave={() => setOver((o) => (o === status ? null : o))}
            onDrop={(e: DragEvent) => { e.preventDefault(); drop(status); }}>
            <header>
              <span className="board-dot" />
              <span className="board-col-title">{STATUS[status]}<span className="hint">{hint}</span></span>
              <span className="board-count">{cards.length}</span>
            </header>
            <div className="board-cards">
              {cards.map((t) => (
                <Card key={t.id} t={t} me={me} onOpen={onOpen} draggable dragging={dragging === t.id}
                  onDragStart={() => setDragging(t.id)} onDragEnd={() => { setDragging(null); setOver(null); }} />
              ))}
              {cards.length === 0 && <p className="hint board-empty">{dragging ? "Drop here" : "No tasks"}</p>}
            </div>
          </section>
        );
      })}
    </div>
  );
}

/** A list grouped by when things are due: the "what do I do next" view. */
export function ListView({ tasks, me, onOpen }: { tasks: TeamTask[]; me: string; onOpen: (id: string) => void }) {
  const today = iso(new Date());
  const week = iso(new Date(Date.now() + 7 * 86_400_000));
  const groups: [string, TeamTask[]][] = [
    ["Overdue", tasks.filter((t) => t.overdue)],
    ["Due today", tasks.filter((t) => !t.overdue && t.due_date === today && t.status !== "done")],
    ["This week", tasks.filter((t) => !t.overdue && t.due_date && t.due_date > today && t.due_date <= week && t.status !== "done")],
    ["Later", tasks.filter((t) => !t.overdue && t.due_date && t.due_date > week && t.status !== "done")],
    ["No due date", tasks.filter((t) => !t.due_date && t.status !== "done")],
    ["Done", tasks.filter((t) => t.status === "done")],
  ];
  return (
    <div className="task-list-view">
      {groups.filter(([, list]) => list.length).map(([label, list]) => (
        <section key={label} className={`tl-group ${label === "Overdue" ? "late" : ""}`}>
          <h3>{label} <span className="board-count">{list.length}</span></h3>
          <ul>
            {list.map((t) => (
              <li key={t.id}>
                <button className="tl-row" onClick={() => onOpen(t.id)}>
                  <StatusChip status={t.status} />
                  <span className="tl-title">{t.title}</span>
                  {t.priority === "high" && <span className="task-priority p-high"><Flag size={11} /> High</span>}
                  <span className="tl-due">{t.due_date ? shortDay(t.due_date) : ""}</span>
                  <span className="tl-who">
                    {t.assignee && <Avatar label={t.assignee} small />}
                    <span>{t.assignee_id === me ? "You" : t.assignee ?? "Nobody"}</span>
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      ))}
      {tasks.length === 0 && <p className="hint">No tasks match.</p>}
    </div>
  );
}

/** Due dates on a month, Monday first. */
export function CalendarView({ tasks, onOpen }: { tasks: TeamTask[]; onOpen: (id: string) => void }) {
  const [month, setMonth] = useState(() => { const d = new Date(); return new Date(d.getFullYear(), d.getMonth(), 1); });
  const days = useMemo(() => {
    const start = new Date(month);
    start.setDate(1 - ((month.getDay() + 6) % 7));
    return Array.from({ length: 42 }, (_, i) => { const d = new Date(start); d.setDate(start.getDate() + i); return d; });
  }, [month]);
  const byDay = useMemo(() => {
    const map: Record<string, TeamTask[]> = {};
    tasks.forEach((t) => { if (t.due_date) (map[t.due_date] ??= []).push(t); });
    return map;
  }, [tasks]);
  const today = iso(new Date());
  const undated = tasks.filter((t) => !t.due_date && t.status !== "done").length;
  return (
    <div className="board-calendar">
      <div className="cal-nav">
        <button className="icon-btn" aria-label="Previous month" onClick={() => setMonth(new Date(month.getFullYear(), month.getMonth() - 1, 1))}><ChevronLeft size={18} /></button>
        <strong>{month.toLocaleDateString([], { month: "long", year: "numeric" })}</strong>
        <button className="icon-btn" aria-label="Next month" onClick={() => setMonth(new Date(month.getFullYear(), month.getMonth() + 1, 1))}><ChevronRight size={18} /></button>
        <button className="secondary small" onClick={() => { const d = new Date(); setMonth(new Date(d.getFullYear(), d.getMonth(), 1)); }}>Today</button>
        {undated > 0 && <span className="hint">{undated} without a due date (see List)</span>}
      </div>
      <div className="cal-grid">
        {["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].map((d) => <span key={d} className="cal-dow">{d}</span>)}
        {days.map((d) => {
          const key = iso(d);
          const list = byDay[key] ?? [];
          return (
            <div key={key} className={`cal-day ${d.getMonth() !== month.getMonth() ? "other" : ""} ${key === today ? "today" : ""}`}>
              <span className="cal-num">{d.getDate()}</span>
              {list.slice(0, 3).map((t) => (
                <button key={t.id} className={`cal-task s-${t.status} ${t.overdue ? "late" : ""}`} style={{ ["--hue" as string]: hueOf(t.assignee ?? "") }}
                  onClick={() => onOpen(t.id)} title={`${t.title} · ${t.assignee ?? "nobody"} · ${STATUS[t.status]}`}>
                  {t.title}
                </button>
              ))}
              {list.length > 3 && <span className="hint cal-more">+{list.length - 3} more</span>}
            </div>
          );
        })}
      </div>
    </div>
  );
}
