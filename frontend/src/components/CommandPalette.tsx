import {
  ArrowRight, BarChart3, Bug, CornerDownLeft, FileText, FolderOpen, Hash, History, LayoutDashboard, ListTodo,
  MessageSquare, MessagesSquare, Plug, Search, Settings, ShieldCheck, Siren, Upload, UserRound, Users, type LucideIcon,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";

import { api, type SearchHit } from "../api";

type Item = { key: string; icon: LucideIcon; title: string; hint?: string; group: string; to: string };

const KIND: Record<SearchHit["kind"], [LucideIcon, string]> = {
  project: [FolderOpen, "Projects"], channel: [Hash, "Channels"], task: [ListTodo, "Tasks"],
  incident: [Siren, "Incidents"], document: [FileText, "Knowledge"], chat: [MessageSquare, "Your chats"],
};

const PROJECT_PAGES: [string, string, LucideIcon][] = [
  ["overview", "Overview", LayoutDashboard], ["chat", "Chat", MessageSquare], ["team", "Team", MessagesSquare],
  ["debug", "Debug", Bug], ["import", "Import", Upload], ["connectors", "Connectors", Plug], ["incidents", "Incidents", Siren],
  ["knowledge", "Knowledge", FileText], ["history", "Debug history", History], ["members", "Members", Users],
  ["settings", "Settings", Settings],
];

/** Open with Ctrl+K (⌘K on a Mac) from anywhere: jump to a page, or find anything by its name. */
export default function CommandPalette() {
  const navigate = useNavigate();
  const location = useLocation();
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<SearchHit[]>([]);
  const [loading, setLoading] = useState(false);
  const [active, setActive] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const projectId = location.pathname.match(/^\/projects\/([^/]+)/)?.[1];

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setOpen((o) => !o);
      }
    };
    const onOpen = () => setOpen(true);
    window.addEventListener("keydown", onKey);
    window.addEventListener("devlens-search", onOpen);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("devlens-search", onOpen);
    };
  }, []);

  useEffect(() => {
    if (open) {
      setQ("");
      setHits([]);
      setActive(0);
      requestAnimationFrame(() => input.current?.focus());
    }
  }, [open]);

  // Search as you type, a moment after you stop.
  useEffect(() => {
    if (q.trim().length < 2) {
      setHits([]);
      return;
    }
    setLoading(true);
    const timer = window.setTimeout(() => {
      api.search(q.trim()).then(setHits, () => setHits([])).finally(() => setLoading(false));
    }, 180);
    return () => window.clearTimeout(timer);
  }, [q]);

  const items = useMemo<Item[]>(() => {
    const needle = q.trim().toLowerCase();
    const pages: Item[] = [
      ...(projectId ? PROJECT_PAGES.map(([path, title, icon]) => ({
        key: `p-${path}`, icon, title: `Go to ${title}`, group: "This project", to: `/projects/${projectId}/${path}`,
      })) : []),
      { key: "home", icon: FolderOpen, title: "Go to all projects", group: "Go to", to: "/" },
      { key: "insights", icon: BarChart3, title: "Go to Insights", group: "Go to", to: "/insights" },
      { key: "activity", icon: ShieldCheck, title: "Go to activity (admins)", group: "Go to", to: "/insights/activity" },
      { key: "profile", icon: UserRound, title: "Go to profile & settings", group: "Go to", to: "/profile" },
    ].filter((i) => !needle || i.title.toLowerCase().includes(needle));
    const found: Item[] = hits.map((h) => {
      const [icon, group] = KIND[h.kind];
      return { key: `${h.kind}-${h.id}`, icon, title: h.title, hint: h.kind === "project" ? undefined : h.project, group, to: h.link };
    });
    return [...found, ...pages];
  }, [q, hits, projectId]);

  useEffect(() => setActive(0), [items.length]);

  if (!open) return null;

  const go = (item?: Item) => {
    if (!item) return;
    setOpen(false);
    navigate(item.to);
  };
  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === "ArrowDown") { e.preventDefault(); setActive((a) => Math.min(items.length - 1, a + 1)); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setActive((a) => Math.max(0, a - 1)); }
    else if (e.key === "Enter") { e.preventDefault(); go(items[active]); }
    else if (e.key === "Escape") setOpen(false);
  };

  let lastGroup = "";
  return (
    <div className="cmdk-backdrop" onMouseDown={() => setOpen(false)}>
      <div className="cmdk" role="dialog" aria-modal="true" aria-label="Search" onMouseDown={(e) => e.stopPropagation()}>
        <div className="cmdk-input">
          <Search size={18} />
          <input ref={input} value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={onKey}
            placeholder="Search projects, channels, tasks, incidents, docs, your chats…" aria-label="Search" />
          <kbd>Esc</kbd>
        </div>
        <ul className="cmdk-list" role="listbox">
          {items.length === 0 && (
            <li className="cmdk-empty">{loading ? "Searching…" : q.trim().length < 2 ? "Type to search." : `Nothing matches “${q}”.`}</li>
          )}
          {items.map((item, i) => {
            const header = item.group !== lastGroup ? <li className="cmdk-group" key={`g-${item.group}`}>{item.group}</li> : null;
            lastGroup = item.group;
            const Icon = item.icon;
            return [
              header,
              <li key={item.key} role="option" aria-selected={i === active}>
                <button className={`cmdk-item ${i === active ? "on" : ""}`} onMouseEnter={() => setActive(i)} onClick={() => go(item)}>
                  <span className="cmdk-icon"><Icon size={15} /></span>
                  <span className="cmdk-title">{item.title}</span>
                  {item.hint && <span className="cmdk-hint">{item.hint}</span>}
                  {i === active ? <CornerDownLeft size={14} className="cmdk-enter" /> : <ArrowRight size={14} className="cmdk-enter dim" />}
                </button>
              </li>,
            ];
          })}
        </ul>
        <div className="cmdk-foot"><span><kbd>↑</kbd><kbd>↓</kbd> to move</span><span><kbd>Enter</kbd> to open</span><span><kbd>Ctrl</kbd>+<kbd>K</kbd> anywhere</span></div>
      </div>
    </div>
  );
}
