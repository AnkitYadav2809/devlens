import {
  BarChart3, BookOpenCheck, Bug, ChevronRight, ChevronsUpDown, Database, History, LayoutDashboard, LayoutGrid, ListTodo, MessageSquare, MessagesSquare, Plug, Settings, Siren, Upload, Users, type LucideIcon,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { Link, NavLink, Navigate, Route, Routes, useLocation, useParams } from "react-router-dom";

import { api, atLeast, type Project, type Role } from "../api";
import ChatPanel from "../components/ChatPanel";
import ConnectorsPanel from "../components/ConnectorsPanel";
import DebugPanel from "../components/DebugPanel";
import HistoryPanel from "../components/HistoryPanel";
import ImportPanel from "../components/ImportPanel";
import IncidentsPanel from "../components/IncidentsPanel";
import KnowledgePanel from "../components/KnowledgePanel";
import MembersPanel from "../components/MembersPanel";
import OverviewPanel from "../components/OverviewPanel";
import TeamPanel from "../components/TeamPanel";
import PostmortemsPanel from "../components/PostmortemsPanel";
import SettingsPanel from "../components/SettingsPanel";
import TopBar from "../components/TopBar";
import TasksPage from "../components/TasksPage";
import Tour from "../components/Tour";
import { PageHeader, ProjectTile } from "../components/ui";

interface Tab {
  path: string;
  label: string;
  icon: LucideIcon;
  /** The section's color: its icon chip in the header and the sidebar. */
  hue: number;
  minRole: Role;
  description: string;
  group: "Workspace" | "Manage";
}

const TABS: Tab[] = [
  { path: "overview", hue: 215, label: "Overview", icon: LayoutDashboard, minRole: "viewer", group: "Workspace",
    description: "Activity, open incidents, knowledge gaps and this week's digest." },
  { path: "chat", hue: 262, label: "Chat", icon: MessageSquare, minRole: "viewer", group: "Workspace",
    description: "Ask questions about this project's knowledge." },
  { path: "team", hue: 160, label: "Team", icon: MessagesSquare, minRole: "viewer", group: "Workspace",
    description: "Talk with your team, assign tasks, and ask @devlens for summaries, status and actions." },
  { path: "tasks", hue: 150, label: "Tasks", icon: ListTodo, minRole: "viewer", group: "Workspace",
    description: "Everything that needs doing: move work along on the board, see what's due, plan on the calendar." },
  { path: "debug", hue: 18, label: "Debug", icon: Bug, minRole: "viewer", group: "Workspace",
    description: "Describe a bug and get root causes backed by verified evidence." },
  { path: "import", hue: 195, label: "Import", icon: Upload, minRole: "member", group: "Workspace",
    description: "Add chats, logs and documents. Everything is redacted before it's stored." },
  { path: "connectors", hue: 38, label: "Connectors", icon: Plug, minRole: "viewer", group: "Workspace",
    description: "Keep this project in sync with Slack, GitHub, Jira, Google Drive and your code." },
  { path: "incidents", hue: 350, label: "Incidents", icon: Siren, minRole: "viewer", group: "Workspace",
    description: "Who did what, when: timelines built from the incident's chats and logs." },
  { path: "postmortems", hue: 235, label: "Postmortems", icon: BookOpenCheck, minRole: "viewer", group: "Workspace",
    description: "What broke, why, and the fix: suggested whenever someone hits a similar problem." },
  { path: "knowledge", hue: 180, label: "Knowledge", icon: Database, minRole: "viewer", group: "Workspace",
    description: "Documents this project's answers are drawn from." },
  { path: "history", hue: 280, label: "Debug history", icon: History, minRole: "viewer", group: "Workspace",
    description: "Past debug analyses for this project." },
  { path: "members", hue: 320, label: "Members", icon: Users, minRole: "viewer", group: "Manage",
    description: "People with access to this project and what they can do." },
  { path: "settings", hue: 210, label: "Settings", icon: Settings, minRole: "admin", group: "Manage",
    description: "Rename the project, review activity, or delete it." },
];

export default function ProjectPage() {
  const { projectId = "" } = useParams();
  const location = useLocation();
  const [project, setProject] = useState<Project | null | undefined>(undefined);

  // Reloaded after role or name changes, so navigation always matches the current role.
  const reload = useCallback(() => {
    api.listProjects().then(
      (ps) => setProject(ps.find((p) => p.id === projectId) ?? null),
      () => setProject(null),
    );
  }, [projectId]);

  useEffect(reload, [reload]);

  if (project === undefined)
    return (
      <>
        <TopBar />
        <div className="center muted">Loading…</div>
      </>
    );
  if (project === null)
    return (
      <>
        <TopBar />
        <main className="page">
          <p>
            Project not found. <Link to="/">Back to projects</Link>
          </p>
        </main>
      </>
    );

  const role = project.role;
  const tabs = TABS.filter((t) => atLeast(role, t.minRole));
  const current = tabs.find((t) => location.pathname.split("/")[3] === t.path);
  // Chat and Team are full-height workspaces with their own headers, like a messaging app.
  const flush = current?.path === "chat" || current?.path === "team";

  const page = (tab: Tab, element: React.ReactNode) => (
    <>
      <PageHeader title={tab.label} description={tab.description} icon={tab.icon} hue={tab.hue} />
      {element}
    </>
  );
  const tab = (path: string) => TABS.find((t) => t.path === path)!;

  return (
    <>
      <TopBar>
        <nav className="breadcrumb" aria-label="Breadcrumb">
          <ChevronRight size={15} />
          <span>{project.name}</span>
          {current && (
            <>
              <ChevronRight size={15} />
              <span>{current.label}</span>
            </>
          )}
        </nav>
      </TopBar>
      <div className="project-layout">
        <aside className="sidebar">
          <Link to="/" className="sidebar-project" title="Switch project">
            <ProjectTile name={project.name} small />
            <div>
              <strong>{project.name}</strong>
              <span className="sidebar-role">{role}</span>
            </div>
            <ChevronsUpDown size={15} className="sidebar-switch" />
          </Link>
          <nav className="nav">
            {(["Workspace", "Manage"] as const).map((group) => (
              <div key={group} style={{ display: "contents" }}>
                <div className="nav-label">{group}</div>
                {tabs
                  .filter((t) => t.group === group)
                  .map(({ path, label, icon: Icon, hue }) => (
                    <NavLink key={path} to={path} style={{ ["--hue" as string]: hue }}>
                      <span className="nav-icon"><Icon size={16} /></span>
                      {label}
                    </NavLink>
                  ))}
              </div>
            ))}
          </nav>
          <div className="sidebar-foot">
            <Link to={`/insights/usage?projects=${project.id}`}>
              <BarChart3 size={15} /> Usage & quality
            </Link>
            <Link to="/">
              <LayoutGrid size={15} /> All projects
            </Link>
          </div>
        </aside>
        <Tour />
        <main className={flush ? "project-content flush" : "project-content"}>
          <Routes>
            <Route path="chat/:conversationId?" element={<ChatPanel projectId={projectId} projectName={project.name} role={role} />} />
            <Route path="overview" element={page(tab("overview"), <OverviewPanel projectId={projectId} role={role} />)} />
            <Route path="team" element={<TeamPanel projectId={projectId} projectName={project.name} role={role} />} />
            <Route path="tasks" element={page(tab("tasks"), <TasksPage projectId={projectId} role={role} />)} />
            <Route path="debug" element={page(tab("debug"), <DebugPanel projectId={projectId} role={role} />)} />
            <Route path="connectors" element={page(tab("connectors"), <ConnectorsPanel projectId={projectId} role={role} />)} />
            <Route path="incidents/:incidentId?" element={page(tab("incidents"), <IncidentsPanel projectId={projectId} role={role} />)} />
            <Route path="postmortems/:postmortemId?" element={page(tab("postmortems"), <PostmortemsPanel projectId={projectId} role={role} />)} />
            {atLeast(role, "member") && (
              <Route path="import" element={page(tab("import"), <ImportPanel projectId={projectId} />)} />
            )}
            <Route
              path="knowledge"
              element={page(tab("knowledge"), <KnowledgePanel projectId={projectId} role={role} />)}
            />
            <Route path="history" element={page(tab("history"), <HistoryPanel projectId={projectId} role={role} />)} />
            <Route
              path="members"
              element={page(tab("members"), <MembersPanel projectId={projectId} role={role} onChange={reload} />)}
            />
            {atLeast(role, "admin") && (
              <Route
                path="settings"
                element={page(tab("settings"), <SettingsPanel project={project} onChange={reload} />)}
              />
            )}
            <Route path="*" element={<Navigate to="overview" replace />} />
          </Routes>
        </main>
      </div>
    </>
  );
}
