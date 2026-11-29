import {
  BookOpenCheck,
  Bug,
  LayoutDashboard,
  Siren,
  ChevronRight,
  Database,
  History,
  Plug,
  MessageSquare,
  MessagesSquare,
  Settings,
  Upload,
  Users,
  type LucideIcon,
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
import { PageHeader } from "../components/ui";

interface Tab {
  path: string;
  label: string;
  icon: LucideIcon;
  minRole: Role;
  description: string;
  group: "Workspace" | "Manage";
}

const TABS: Tab[] = [
  { path: "overview", label: "Overview", icon: LayoutDashboard, minRole: "viewer", group: "Workspace",
    description: "Activity, open incidents, knowledge gaps and this week's digest." },
  { path: "chat", label: "Chat", icon: MessageSquare, minRole: "viewer", group: "Workspace",
    description: "Ask questions about this project's knowledge." },
  { path: "team", label: "Team", icon: MessagesSquare, minRole: "viewer", group: "Workspace",
    description: "Talk with your team, assign tasks, and ask @devlens for summaries, status and actions." },
  { path: "debug", label: "Debug", icon: Bug, minRole: "viewer", group: "Workspace",
    description: "Describe a bug and get root causes backed by verified evidence." },
  { path: "import", label: "Import", icon: Upload, minRole: "member", group: "Workspace",
    description: "Add chats, logs and documents. Everything is redacted before it's stored." },
  { path: "connectors", label: "Connectors", icon: Plug, minRole: "viewer", group: "Workspace",
    description: "Keep this project in sync with Slack, GitHub, Jira, Google Drive and your code." },
  { path: "incidents", label: "Incidents", icon: Siren, minRole: "viewer", group: "Workspace",
    description: "Who did what, when: timelines built from the incident's chats and logs." },
  { path: "postmortems", label: "Postmortems", icon: BookOpenCheck, minRole: "viewer", group: "Workspace",
    description: "What broke, why, and the fix: suggested whenever someone hits a similar problem." },
  { path: "knowledge", label: "Knowledge", icon: Database, minRole: "viewer", group: "Workspace",
    description: "Documents this project's answers are drawn from." },
  { path: "history", label: "Debug history", icon: History, minRole: "viewer", group: "Workspace",
    description: "Past debug analyses for this project." },
  { path: "members", label: "Members", icon: Users, minRole: "viewer", group: "Manage",
    description: "People with access to this project and what they can do." },
  { path: "settings", label: "Settings", icon: Settings, minRole: "admin", group: "Manage",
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
  const isChat = current?.path === "chat";

  const page = (tab: Tab, element: React.ReactNode) => (
    <>
      <PageHeader title={tab.label} description={tab.description} />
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
          <div className="sidebar-project">
            <span className="tile sm">{project.name.slice(0, 2)}</span>
            <div>
              <strong>{project.name}</strong>
              <span className={`badge role-${role}`}>{role}</span>
            </div>
          </div>
          <nav className="nav">
            {(["Workspace", "Manage"] as const).map((group) => (
              <div key={group} style={{ display: "contents" }}>
                <div className="nav-label">{group}</div>
                {tabs
                  .filter((t) => t.group === group)
                  .map(({ path, label, icon: Icon }) => (
                    <NavLink key={path} to={path}>
                      <Icon size={17} />
                      {label}
                    </NavLink>
                  ))}
              </div>
            ))}
          </nav>
          <div className="sidebar-foot stack" style={{ gap: "0.4rem" }}>
            <Link to={`/insights/usage?projects=${project.id}`} className="small">
              Usage & quality for this project
            </Link>
            <Link to="/" className="small muted">
              All projects
            </Link>
          </div>
        </aside>
        <main className={isChat ? "project-content flush" : "project-content"}>
          <Routes>
            <Route path="chat/:conversationId?" element={<ChatPanel projectId={projectId} projectName={project.name} role={role} />} />
            <Route path="overview" element={page(tab("overview"), <OverviewPanel projectId={projectId} role={role} />)} />
            <Route path="team" element={page(tab("team"), <TeamPanel projectId={projectId} role={role} />)} />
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
