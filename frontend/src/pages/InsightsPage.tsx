import { ChevronDown, Gauge, ShieldCheck, ThumbsUp } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { NavLink, Navigate, Route, Routes, useLocation, useSearchParams } from "react-router-dom";

import { api, type InsightFilters, type Project } from "../api";
import ActivityLog from "../components/ActivityLog";
import QualityDashboard from "../components/QualityDashboard";
import TopBar from "../components/TopBar";
import UsageDashboard from "../components/UsageDashboard";
import { PageHeader } from "../components/ui";

const PRESETS = [
  { key: "7d", label: "7 days", days: 7 },
  { key: "30d", label: "30 days", days: 30 },
  { key: "90d", label: "90 days", days: 90 },
] as const;

const iso = (d: Date) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

/** Filter state lives in the URL, so a filtered view can be bookmarked or shared. */
export function useInsightFilters() {
  const [params, setParams] = useSearchParams();
  const range = params.get("range") ?? "30d";
  const preset = PRESETS.find((p) => p.key === range);
  const today = new Date();
  const start = preset
    ? iso(new Date(today.getFullYear(), today.getMonth(), today.getDate() - preset.days + 1))
    : params.get("start") ?? iso(today);
  const end = preset ? iso(today) : params.get("end") ?? iso(today);
  const filters: InsightFilters = {
    start,
    end,
    project_ids: params.get("projects")?.split(",").filter(Boolean) ?? [],
    feature: params.get("feature") ?? undefined,
    model: params.get("model") ?? undefined,
    user_id: params.get("user") ?? undefined,
  };
  const set = (patch: Record<string, string | null>) =>
    setParams((p) => {
      const next = new URLSearchParams(p);
      for (const [k, v] of Object.entries(patch)) {
        if (v) next.set(k, v);
        else next.delete(k);
      }
      return next;
    });
  return { filters, range, set };
}

function ProjectPicker({
  projects,
  selected,
  onChange,
}: {
  projects: Project[];
  selected: string[];
  onChange: (ids: string[]) => void;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => !ref.current?.contains(e.target as Node) && setOpen(false);
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);

  const label =
    selected.length === 0
      ? "All projects"
      : selected.length === 1
        ? projects.find((p) => p.id === selected[0])?.name ?? "1 project"
        : `${selected.length} projects`;
  const toggle = (id: string) =>
    onChange(selected.includes(id) ? selected.filter((s) => s !== id) : [...selected, id]);

  return (
    <div className="popover" ref={ref}>
      <button className="secondary sm" aria-expanded={open} onClick={() => setOpen(!open)}>
        {label} <ChevronDown size={14} />
      </button>
      {open && (
        <div className="popover-panel" role="group" aria-label="Projects">
          <label>
            <input type="checkbox" checked={selected.length === 0} onChange={() => onChange([])} />
            All projects
          </label>
          {projects.map((p) => (
            <label key={p.id}>
              <input type="checkbox" checked={selected.includes(p.id)} onChange={() => toggle(p.id)} />
              <span className="grow">{p.name}</span>
              <span className={`badge role-${p.role}`}>{p.role}</span>
            </label>
          ))}
        </div>
      )}
    </div>
  );
}

/** The one filter row above every dashboard: date range first, then scope. */
export function FilterBar({ children, actions }: { children?: ReactNode; actions?: ReactNode }) {
  const { filters, range, set } = useInsightFilters();
  const [projects, setProjects] = useState<Project[]>([]);
  useEffect(() => {
    api.listProjects().then(setProjects, () => {});
  }, []);

  return (
    <div className="filters">
      <div className="segmented" role="group" aria-label="Date range">
        {PRESETS.map((p) => (
          <button
            key={p.key}
            className={range === p.key ? "on" : ""}
            aria-pressed={range === p.key}
            onClick={() => set({ range: p.key, start: null, end: null })}
          >
            {p.label}
          </button>
        ))}
        <button
          className={range === "custom" ? "on" : ""}
          aria-pressed={range === "custom"}
          onClick={() => set({ range: "custom", start: filters.start, end: filters.end })}
        >
          Custom
        </button>
      </div>
      {range === "custom" && (
        <>
          <input
            type="date"
            aria-label="Start date"
            value={filters.start}
            max={filters.end}
            onChange={(e) => e.target.value && set({ start: e.target.value })}
          />
          <span className="muted small">to</span>
          <input
            type="date"
            aria-label="End date"
            value={filters.end}
            min={filters.start}
            onChange={(e) => e.target.value && set({ end: e.target.value })}
          />
        </>
      )}
      <ProjectPicker
        projects={projects}
        selected={filters.project_ids ?? []}
        onChange={(ids) => set({ projects: ids.join(",") || null })}
      />
      {children}
      <span className="spacer" />
      {actions}
    </div>
  );
}

export default function InsightsPage() {
  // Keep the filters when switching dashboards.
  const { search } = useLocation();
  const tabs = useMemo(
    () => [
      { path: "usage", label: "Usage & cost", icon: Gauge },
      { path: "quality", label: "Quality", icon: ThumbsUp },
      { path: "activity", label: "Activity (admins)", icon: ShieldCheck },
    ],
    [],
  );
  return (
    <>
      <TopBar />
      <main className="page" style={{ maxWidth: 1440 }}>
        <PageHeader title="Insights" description="Model usage, cost, answer quality, and who did what across your projects." />
        <nav className="insights-nav">
          {tabs.map(({ path, label, icon: Icon }) => (
            <NavLink key={path} to={{ pathname: path, search }}>
              <Icon size={16} /> {label}
            </NavLink>
          ))}
        </nav>
        <Routes>
          <Route path="usage" element={<UsageDashboard />} />
          <Route path="quality" element={<QualityDashboard />} />
          <Route path="activity" element={<ActivityLog />} />
          <Route path="*" element={<Navigate to="usage" replace />} />
        </Routes>
      </main>
    </>
  );
}
