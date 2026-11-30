import {
  ArrowRight, AtSign, Bell, Bug, CalendarClock, CheckCircle2, ClipboardCheck, Database, FileText, FolderOpen,
  ListTodo, MessageSquare, MessagesSquare, Plug, Plus, Rocket, Siren, Sparkles, UserPlus, Users, type LucideIcon,
} from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";

import { api, type AppNotification, type Home, type HomeTask, type Project } from "../api";
import { useAuth } from "../auth";
import { StatusChip } from "../components/TeamTasks";
import { Alert, EmptyState, ProjectTile, hueOf } from "../components/ui";

function ago(iso: string | null) {
  if (!iso) return "No activity yet";
  const s = Math.round((Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return "Active just now";
  if (s < 3600) return `Active ${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `Active ${Math.floor(s / 3600)} h ago`;
  if (s < 86400 * 30) return `Active ${Math.floor(s / 86400)} d ago`;
  return `Active ${new Date(iso).toLocaleDateString()}`;
}

function when(iso: string | null) {
  if (!iso) return "";
  const s = Math.round((Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return "now";
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  if (s < 86400) return `${Math.floor(s / 3600)}h`;
  return `${Math.floor(s / 86400)}d`;
}

function day(iso: string) {
  return new Date(`${iso}T00:00:00`).toLocaleDateString([], { day: "numeric", month: "short" });
}

// What a notification is about, as an icon and a color.
const KIND: Record<string, [LucideIcon, number]> = {
  mention: [AtSign, 262], task_assigned: [ListTodo, 160], task_review: [ClipboardCheck, 38], task_changes: [ListTodo, 18],
  task_extension: [CalendarClock, 38], task_due: [CalendarClock, 350], task_done: [CheckCircle2, 150],
  task_approved: [CheckCircle2, 150], task_update: [MessageSquare, 215], project_invite: [UserPlus, 320],
  member_joined: [Users, 320], incident_critical: [Siren, 350], incident_opened: [Siren, 350],
  approval_needed: [ClipboardCheck, 38], fix_ready: [Rocket, 160], deploy_failed: [Siren, 350], regression: [Bug, 18],
  sync_failed: [Plug, 18], dm: [MessageSquare, 262], thread_reply: [MessagesSquare, 262],
};

function TaskLine({ t }: { t: HomeTask }) {
  return (
    <li>
      <Link to={`/projects/${t.project_id}/team?task=${t.id}`} className="home-task">
        <span className="home-task-dot" style={{ ["--hue" as string]: hueOf(t.project) }} />
        <span className="home-task-main">
          <span className="home-task-title">{t.title}</span>
          <span className="home-task-meta">
            {t.project}
            {t.due_date && <> · <span className={t.overdue ? "danger-text" : ""}>{t.overdue ? "overdue " : "due "}{day(t.due_date)}</span></>}
            {t.extension && <> · asked for more time</>}
          </span>
        </span>
        <StatusChip status={t.status} />
      </Link>
    </li>
  );
}

function Setup({ home, first }: { home: Home; first: Project }) {
  const base = `/projects/${first.id}`;
  const steps = [
    { done: home.setup.knowledge, icon: Database, title: "Add knowledge", text: "Import chats, logs or docs", to: `${base}/import` },
    { done: home.setup.connector, icon: Plug, title: "Connect a source", text: "Slack, GitHub, Jira, Drive", to: `${base}/connectors` },
    { done: home.setup.teammates, icon: UserPlus, title: "Invite your team", text: "Work and chat together", to: `${base}/members` },
    { done: home.setup.asked, icon: MessageSquare, title: "Ask a question", text: "Chat or debug with evidence", to: `${base}/chat` },
  ];
  const done = steps.filter((s) => s.done).length;
  if (done === steps.length) return null;
  return (
    <section className="home-card home-setup">
      <div className="home-card-head">
        <div>
          <h2><Rocket size={17} /> Get set up</h2>
          <p className="hint">In {first.name}: {done} of {steps.length} done</p>
        </div>
        <div className="home-progress" aria-label={`${done} of ${steps.length} done`}>
          <span style={{ width: `${(done / steps.length) * 100}%` }} />
        </div>
      </div>
      <div className="home-steps">
        {steps.map(({ done: ok, icon: Icon, title, text, to }) => (
          <Link key={title} to={to} className={`home-step ${ok ? "done" : ""}`}>
            <span className="home-step-icon">{ok ? <CheckCircle2 size={18} /> : <Icon size={18} />}</span>
            <strong>{title}</strong>
            <span>{ok ? "Done" : text}</span>
          </Link>
        ))}
      </div>
    </section>
  );
}

export default function ProjectsPage() {
  const { user } = useAuth();
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [home, setHome] = useState<Home | null>(null);
  const [activity, setActivity] = useState<AppNotification[]>([]);
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.listProjects().then(setProjects, (e) => setError(e.message));
    api.home().then(setHome, () => {});
    api.notifications().then((r) => setActivity(r.items.slice(0, 6)), () => {});
  }, []);

  const create = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      const project = await api.createProject(name.trim());
      setProjects((ps) => [project, ...(ps ?? [])]);
      setName("");
      api.home().then(setHome, () => {});
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const hour = new Date().getHours();
  const greeting = hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";
  const firstName = (user?.display_name || user?.email.split("@")[0] || "").split(" ")[0];
  const stats = new Map((home?.projects ?? []).map((p) => [p.id, p]));
  const waiting = (home?.my_tasks.length ?? 0) + (home?.to_review.length ?? 0);
  const unread = home?.projects.reduce((n, p) => n + p.unread_team, 0) ?? 0;
  const incidents = home?.projects.reduce((n, p) => n + p.open_incidents, 0) ?? 0;

  return (
    <>
      <section className="projects-hero">
        <div className="projects-hero-text">
          <span className="projects-hero-kicker"><Sparkles size={14} /> Your workspace</span>
          <h1>{greeting}{firstName ? `, ${firstName}` : ""}</h1>
          <p>
            {home === null ? "Pick a project to chat with its knowledge, debug with evidence, and work with your team."
              : waiting || unread || incidents
                ? [waiting && `${waiting} task${waiting === 1 ? "" : "s"} waiting on you`,
                   unread && `${unread} unread team message${unread === 1 ? "" : "s"}`,
                   incidents && `${incidents} open incident${incidents === 1 ? "" : "s"}`].filter(Boolean).join(" · ")
                : "You're all caught up. Pick a project to chat with its knowledge, debug with evidence, or plan with your team."}
          </p>
        </div>
        <form className="projects-create" onSubmit={create}>
          <input placeholder="Name a new project" aria-label="New project name" required maxLength={200} value={name}
            onChange={(e) => setName(e.target.value)} />
          <button type="submit" disabled={!name.trim()}><Plus size={16} /> Create</button>
        </form>
      </section>
      {error && <Alert kind="error">{error}</Alert>}

      {projects === null ? (
        <p className="muted">Loading…</p>
      ) : projects.length === 0 ? (
        <EmptyState icon={FolderOpen} title="No projects yet">
          <p>Create a project, import your team's chats and logs, then start asking questions.</p>
        </EmptyState>
      ) : (
        <div className="home-grid">
          <div className="home-main">
            {home && <Setup home={home} first={projects[projects.length - 1]} />}

            <div className="section-title projects-title">
              <h2>Projects</h2>
              <span className="badge">{projects.length}</span>
            </div>
            <div className="project-grid">
              {projects.map((p) => {
                const st = stats.get(p.id);
                return (
                  <Link key={p.id} to={`/projects/${p.id}`} className="project-card" style={{ ["--hue" as string]: hueOf(p.name) }}>
                    <span className="project-banner" aria-hidden />
                    <div className="project-card-top">
                      <ProjectTile name={p.name} />
                      <span className={`badge role-${p.role}`}>{p.role}</span>
                    </div>
                    <div className="project-card-name">
                      <strong>{p.name}</strong>
                      <span className="hint">{st ? ago(st.last_activity_at) : " "}</span>
                    </div>
                    {st && (
                      <div className="project-stats">
                        <span title="Documents"><FileText size={14} /> {st.documents.toLocaleString()}</span>
                        <span title="Connected sources"><Plug size={14} /> {st.connectors}</span>
                        <span title="People"><Users size={14} /> {st.members}</span>
                      </div>
                    )}
                    {st && (st.unread_team > 0 || st.my_open_tasks > 0 || st.open_incidents > 0) && (
                      <div className="project-signals">
                        {st.unread_team > 0 && <span className="signal sig-team"><MessagesSquare size={12} /> {st.unread_team} unread</span>}
                        {st.my_open_tasks > 0 && <span className="signal sig-tasks"><ListTodo size={12} /> {st.my_open_tasks} for you</span>}
                        {st.open_incidents > 0 && <span className="signal sig-incident"><Siren size={12} /> {st.open_incidents} incident{st.open_incidents > 1 ? "s" : ""}</span>}
                      </div>
                    )}
                    <div className="meta">
                      <span>Created {new Date(p.created_at).toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" })}</span>
                      <span className="project-open">Open <ArrowRight size={15} className="arrow" /></span>
                    </div>
                  </Link>
                );
              })}
            </div>
          </div>

          <aside className="home-side">
            <section className="home-card">
              <div className="home-card-head"><h2><ListTodo size={17} /> Your work</h2></div>
              {home && waiting === 0 ? (
                <div className="home-empty">
                  <span><CheckCircle2 size={22} /></span>
                  <strong>You're all caught up</strong>
                  <p className="hint">Tasks assigned to you, and ones waiting for your review, show up here.</p>
                </div>
              ) : (
                <>
                  {!!home?.to_review.length && (
                    <>
                      <h3 className="home-sub">Waiting for your review <span className="count attention">{home.to_review.length}</span></h3>
                      <ul className="home-tasks">{home.to_review.map((t) => <TaskLine key={t.id} t={t} />)}</ul>
                    </>
                  )}
                  {!!home?.my_tasks.length && (
                    <>
                      <h3 className="home-sub">Assigned to you <span className="count">{home.my_tasks.length}</span></h3>
                      <ul className="home-tasks">{home.my_tasks.map((t) => <TaskLine key={t.id} t={t} />)}</ul>
                    </>
                  )}
                </>
              )}
            </section>

            <section className="home-card">
              <div className="home-card-head"><h2><Bell size={17} /> Recent activity</h2></div>
              {activity.length === 0 ? (
                <p className="hint">Mentions, tasks, invites, fixes and incidents show up here.</p>
              ) : (
                <ul className="home-activity">
                  {activity.map((n) => {
                    const [Icon, hue] = KIND[n.kind] ?? [Bell, 200];
                    const body = (
                      <>
                        <span className="home-activity-icon" style={{ ["--hue" as string]: hue }}><Icon size={14} /></span>
                        <span className="home-activity-text">
                          <span className={n.read ? "" : "unread"}>{n.title}</span>
                        </span>
                        <span className="hint">{when(n.created_at)}</span>
                      </>
                    );
                    return (
                      <li key={n.id}>
                        {n.link?.startsWith("/") ? <Link to={n.link}>{body}</Link> : <div>{body}</div>}
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>
          </aside>
        </div>
      )}
    </>
  );
}
