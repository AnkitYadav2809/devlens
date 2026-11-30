import { CalendarDays, Columns3, List, Plus, Search } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";

import { api, atLeast, type Role, type TeamMember, type TeamTask } from "../api";
import { useAuth } from "../auth";
import { onLive } from "../live";
import { BoardView, CalendarView, ListView } from "./TaskBoard";
import { NewTaskDialog, TaskDialog } from "./TeamTasks";
import { Alert, Avatar } from "./ui";

type View = "board" | "list" | "calendar";
type Scope = "mine" | "created" | "review" | "all";

const VIEW_KEY = "devlens.tasks.view";

/**
 * The project's tasks on one page: a board to move work along, a list of what's due, a calendar.
 * Members see the tasks they're on (assigned or set by them); admins see everyone's.
 */
export default function TasksPage({ projectId, role }: { projectId: string; role: Role }) {
  const { user } = useAuth();
  const me = user?.id ?? "";
  const admin = role === "admin";
  const [params, setParams] = useSearchParams();
  const [view, setView] = useState<View>(() => {
    try { return (localStorage.getItem(VIEW_KEY) as View) || "board"; } catch { return "board"; }
  });
  const [scope, setScope] = useState<Scope>(admin ? "all" : "mine");
  const [person, setPerson] = useState("");
  const [query, setQuery] = useState("");
  const [tasks, setTasks] = useState<TeamTask[]>([]);
  const [counts, setCounts] = useState({ mine: 0, review: 0 });
  const [members, setMembers] = useState<TeamMember[]>([]);
  const [adding, setAdding] = useState(false);
  const [version, setVersion] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const openTask = params.get("task");

  const chooseView = (v: View) => {
    setView(v);
    try { localStorage.setItem(VIEW_KEY, v); } catch { /* fine */ }
  };

  const load = useCallback(() => {
    // Active tasks, plus the recently finished ones for the Done column and calendar.
    Promise.all([api.tasks(projectId, scope), scope === "review" ? null : api.tasks(projectId, scope, true)]).then(([open, closed]) => {
      setTasks([...open.items, ...(closed?.items.filter((t) => t.status === "done") ?? [])]);
      setCounts(open.counts);
    }, (e) => setError((e as Error).message)).finally(() => setLoading(false));
  }, [projectId, scope]);
  useEffect(load, [load, version]);

  useEffect(() => {
    api.teamMembers(projectId).then((list) => setMembers(list.filter((m) => !m.agent)), () => {});
  }, [projectId]);

  // Live: someone moved, assigned or finished a task you can see.
  useEffect(() => onLive((ev) => { if (ev.event === "task" || ev.event === "ready") setVersion((v) => v + 1); }, projectId), [projectId]);

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return tasks.filter((t) => (!person || t.assignee_id === person) && (!q || t.title.toLowerCase().includes(q)));
  }, [tasks, person, query]);

  const setTaskParam = (id: string | null) => setParams((p) => {
    const next = new URLSearchParams(p);
    if (id) next.set("task", id); else next.delete("task");
    return next;
  }, { replace: true });

  const scopes: [Scope, string, number?][] = [
    ["mine", "Assigned to me", counts.mine],
    ["created", "Set by me"],
    ["review", "To review", counts.review],
    ...(admin ? [["all", "All tasks"] as [Scope, string]] : []),
  ];

  return (
    <div className="tasks-page">
      <div className="tasks-toolbar">
        <div className="tasks-scopes" role="tablist">
          {scopes.map(([key, label, n]) => (
            <button key={key} role="tab" aria-selected={scope === key} className={scope === key ? "on" : ""} onClick={() => setScope(key)}>
              {label}{n ? <span className={`count ${key === "review" ? "attention" : ""}`}>{n}</span> : null}
            </button>
          ))}
        </div>
        <span className="grow" />
        <label className="tasks-search">
          <Search size={15} />
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Filter tasks" aria-label="Filter tasks" />
        </label>
        <div className="segmented" role="group" aria-label="View">
          <button className={view === "board" ? "on" : ""} onClick={() => chooseView("board")}><Columns3 size={14} /> Board</button>
          <button className={view === "list" ? "on" : ""} onClick={() => chooseView("list")}><List size={14} /> List</button>
          <button className={view === "calendar" ? "on" : ""} onClick={() => chooseView("calendar")}><CalendarDays size={14} /> Calendar</button>
        </div>
        {atLeast(role, "member") && <button onClick={() => setAdding(true)}><Plus size={15} /> New task</button>}
      </div>

      {admin && scope === "all" && members.length > 1 && (
        <div className="tasks-people">
          <button className={`board-chip ${person === "" ? "on" : ""}`} onClick={() => setPerson("")}>Everyone</button>
          {members.map((m) => (
            <button key={m.id} className={`board-chip ${person === m.id ? "on" : ""}`} onClick={() => setPerson(person === m.id ? "" : m.id)}>
              <Avatar label={m.name} small /> {m.id === me ? "Me" : m.name.split(" ")[0]}
            </button>
          ))}
        </div>
      )}
      {!admin && (
        <p className="hint tasks-scope-note">You see the tasks you're on: assigned to you or set by you. Admins see everyone's.</p>
      )}
      {error && <Alert kind="error">{error}</Alert>}

      {loading ? <p className="hint">Loading…</p> : view === "board" ? (
        <BoardView projectId={projectId} tasks={shown} me={me} onOpen={setTaskParam} onMoved={load} onError={setError} />
      ) : view === "list" ? (
        <ListView tasks={shown} me={me} onOpen={setTaskParam} />
      ) : (
        <CalendarView tasks={shown} onOpen={setTaskParam} />
      )}

      {openTask && (
        <TaskDialog projectId={projectId} taskId={openTask} role={role} me={me} members={members} version={version}
          onClose={() => setTaskParam(null)} />
      )}
      {adding && (
        <NewTaskDialog projectId={projectId} role={role} me={me} members={members} onClose={() => setAdding(false)}
          onCreated={(t) => { load(); setTaskParam(t.id); }} />
      )}
    </div>
  );
}
