import { CalendarDays, ChevronLeft, ChevronRight, Columns3, Flag, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useState, type DragEvent } from "react";

import { api, type Role, type TaskActionKind, type TaskStatus, type TeamMember, type TeamTask } from "../api";
import { STATUS } from "./TeamTasks";
import { Alert, Avatar, hueOf } from "./ui";

const COLUMNS: { status: TaskStatus; hue: number }[] = [
  { status: "open", hue: 215 }, { status: "in_progress", hue: 170 }, { status: "in_review", hue: 38 }, { status: "done", hue: 150 },
];

/** Moving a card means taking the step that leads there, if the rules allow you to. */
function stepFor(from: TaskStatus, to: TaskStatus): TaskActionKind | null {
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

function iso(d: Date) {
  return new Date(d.getTime() - d.getTimezoneOffset() * 60_000).toISOString().slice(0, 10);
}

export default function TaskBoard({ projectId, role, me, members, version, onOpen, onClose }: {
  projectId: string; role: Role; me: string; members: TeamMember[]; version: number;
  onOpen: (id: string) => void; onClose: () => void;
}) {
  const [view, setView] = useState<"board" | "calendar">("board");
  const [person, setPerson] = useState("");
  const [tasks, setTasks] = useState<TeamTask[]>([]);
  const [dragging, setDragging] = useState<string | null>(null);
  const [over, setOver] = useState<TaskStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [month, setMonth] = useState(() => { const d = new Date(); return new Date(d.getFullYear(), d.getMonth(), 1); });

  const load = useCallback(() => {
    Promise.all([api.tasks(projectId, "all"), api.tasks(projectId, "all", true)]).then(([open, closed]) => {
      setTasks([...open.items, ...closed.items.filter((t) => t.status === "done")]);
    }, (e) => setError((e as Error).message));
  }, [projectId]);
  useEffect(load, [load, version]);

  useEffect(() => {
    const esc = (e: globalThis.KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [onClose]);

  const shown = useMemo(() => tasks.filter((t) => !person || t.assignee_id === person), [tasks, person]);
  const people = members.filter((m) => !m.agent);

  const drop = async (to: TaskStatus) => {
    setOver(null);
    const t = tasks.find((x) => x.id === dragging);
    setDragging(null);
    if (!t) return;
    const step = stepFor(t.status, to);
    if (!step) {
      if (t.status !== to) setError(`A task can't go straight from ${STATUS[t.status]} to ${STATUS[to]}.`);
      return;
    }
    if (!t.can?.includes(step)) {
      setError(WHY[step] ?? "You can't move this task.");
      return;
    }
    const note = step === "request_changes" ? window.prompt("What still needs doing?") : undefined;
    if (step === "request_changes" && !note) return;
    setError(null);
    setTasks((list) => list.map((x) => (x.id === t.id ? { ...x, status: to } : x)));  // move it now, confirm after
    try {
      await api.taskAction(projectId, t.id, step, note ?? undefined);
    } catch (err) {
      setError((err as Error).message);
    }
    load();
  };

  // Calendar: the month's weeks, Monday first.
  const days = useMemo(() => {
    const first = new Date(month);
    const start = new Date(first);
    start.setDate(1 - ((first.getDay() + 6) % 7));
    return Array.from({ length: 42 }, (_, i) => { const d = new Date(start); d.setDate(start.getDate() + i); return d; });
  }, [month]);
  const byDay = useMemo(() => {
    const map: Record<string, TeamTask[]> = {};
    shown.forEach((t) => { if (t.due_date) (map[t.due_date] ??= []).push(t); });
    return map;
  }, [shown]);
  const today = iso(new Date());

  return (
    <div className="board-overlay" role="dialog" aria-modal="true" aria-label="Task board">
      <header className="board-head">
        <h2>Tasks</h2>
        <div className="segmented">
          <button className={view === "board" ? "on" : ""} onClick={() => setView("board")}><Columns3 size={14} /> Board</button>
          <button className={view === "calendar" ? "on" : ""} onClick={() => setView("calendar")}><CalendarDays size={14} /> Calendar</button>
        </div>
        <div className="board-people">
          <button className={`board-chip ${person === "" ? "on" : ""}`} onClick={() => setPerson("")}>Everyone</button>
          {people.map((m) => (
            <button key={m.id} className={`board-chip ${person === m.id ? "on" : ""}`} onClick={() => setPerson(person === m.id ? "" : m.id)}>
              <Avatar label={m.name} small /> {m.id === me ? "Me" : m.name.split(" ")[0]}
            </button>
          ))}
        </div>
        <span className="hint board-role">{role === "admin" ? "Drag cards to move them" : "Drag your own cards along"}</span>
        <button className="icon-btn" aria-label="Close board" onClick={onClose}><X size={20} /></button>
      </header>
      {error && <div className="board-error"><Alert kind="error">{error}</Alert></div>}

      {view === "board" ? (
        <div className="board-columns">
          {COLUMNS.map(({ status, hue }) => {
            const cards = shown.filter((t) => t.status === status);
            return (
              <section key={status} className={`board-col ${over === status ? "over" : ""}`} style={{ ["--hue" as string]: hue }}
                onDragOver={(e: DragEvent) => { e.preventDefault(); setOver(status); }}
                onDragLeave={() => setOver((o) => (o === status ? null : o))}
                onDrop={(e: DragEvent) => { e.preventDefault(); drop(status); }}>
                <header><span className="board-dot" /> {STATUS[status]} <span className="board-count">{cards.length}</span></header>
                <div className="board-cards">
                  {cards.map((t) => (
                    <button key={t.id} draggable className={`board-card ${t.overdue ? "overdue" : ""} ${dragging === t.id ? "dragging" : ""}`}
                      onDragStart={(e) => { setDragging(t.id); e.dataTransfer.effectAllowed = "move"; }}
                      onDragEnd={() => { setDragging(null); setOver(null); }}
                      onClick={() => onOpen(t.id)}>
                      <span className="board-card-title">{t.title}</span>
                      <span className="board-card-meta">
                        {t.priority === "high" && <span className="task-priority p-high"><Flag size={11} /> high</span>}
                        {t.due_date && <span className={t.overdue ? "danger-text" : ""}>{new Date(`${t.due_date}T00:00:00`).toLocaleDateString([], { day: "numeric", month: "short" })}</span>}
                        <span className="grow" />
                        {t.assignee && <Avatar label={t.assignee} small />}
                      </span>
                    </button>
                  ))}
                  {cards.length === 0 && <p className="hint board-empty">Nothing here</p>}
                </div>
              </section>
            );
          })}
        </div>
      ) : (
        <div className="board-calendar">
          <div className="cal-nav">
            <button className="icon-btn" aria-label="Previous month" onClick={() => setMonth(new Date(month.getFullYear(), month.getMonth() - 1, 1))}><ChevronLeft size={18} /></button>
            <strong>{month.toLocaleDateString([], { month: "long", year: "numeric" })}</strong>
            <button className="icon-btn" aria-label="Next month" onClick={() => setMonth(new Date(month.getFullYear(), month.getMonth() + 1, 1))}><ChevronRight size={18} /></button>
          </div>
          <div className="cal-grid">
            {["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].map((d) => <span key={d} className="cal-dow">{d}</span>)}
            {days.map((d) => {
              const key = iso(d);
              return (
                <div key={key} className={`cal-day ${d.getMonth() !== month.getMonth() ? "other" : ""} ${key === today ? "today" : ""}`}>
                  <span className="cal-num">{d.getDate()}</span>
                  {(byDay[key] ?? []).slice(0, 3).map((t) => (
                    <button key={t.id} className={`cal-task s-${t.status}`} style={{ ["--hue" as string]: hueOf(t.assignee ?? "") }}
                      onClick={() => onOpen(t.id)} title={`${t.title} · ${t.assignee ?? "nobody"}`}>
                      {t.title}
                    </button>
                  ))}
                  {(byDay[key]?.length ?? 0) > 3 && <span className="hint cal-more">+{byDay[key].length - 3} more</span>}
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
