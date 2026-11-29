import { CheckCircle2, Clock, ExternalLink, Loader2, MinusCircle, RefreshCw, Rocket, XCircle } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { IncidentButton } from "./IncidentButton";
import { api, type CiEnvironment, type CiRun, type CiStatus } from "../api";
import { LogoPlate } from "./SourceLogo";
import { Alert } from "./ui";

type Tone = "ok" | "bad" | "busy" | "wait" | "off";

const RUN_TONE: Record<CiRun["state"], Tone> = {
  success: "ok", failure: "bad", running: "busy", queued: "wait", waiting: "wait", cancelled: "off", skipped: "off",
};
const ENV_TONE: Record<CiEnvironment["state"], Tone> = {
  success: "ok", failure: "bad", error: "bad", in_progress: "busy", queued: "wait", pending: "wait", inactive: "off",
};
const ENV_LABEL: Record<CiEnvironment["state"], string> = {
  success: "Deployed", failure: "Deploy failed", error: "Deploy errored", in_progress: "Deploying",
  queued: "Queued", pending: "Pending", inactive: "Replaced",
};

function StateIcon({ tone, size = 16 }: { tone: Tone; size?: number }) {
  const Icon = { ok: CheckCircle2, bad: XCircle, busy: Loader2, wait: Clock, off: MinusCircle }[tone];
  return <Icon size={size} className={`ci-icon ${tone}${tone === "busy" ? " spin" : ""}`} aria-hidden="true" />;
}

function ago(iso: string | null): string {
  if (!iso) return "";
  const minutes = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 60 * 24) return `${Math.round(minutes / 60)} h ago`;
  return `${Math.round(minutes / 60 / 24)} d ago`;
}

function duration(seconds: number | null): string {
  if (seconds === null) return "";
  return seconds >= 60 ? `${Math.floor(seconds / 60)}m ${seconds % 60}s` : `${seconds}s`;
}

const busy = (s: CiStatus) =>
  s.runs.some((r) => r.state === "running" || r.state === "queued") ||
  s.environments.some((e) => e.state === "in_progress" || e.state === "queued");

/** CI/CD status for the project's GitHub repositories, refreshed while anything is running. */
export function useCi(projectId: string) {
  const [data, setData] = useState<CiStatus[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const load = useCallback(() => {
    setLoading(true);
    api.ci(projectId).then(
      (d) => {
        setData(d);
        setError(null);
        setLoading(false);
      },
      (e: Error) => {
        setError(e.message);
        setLoading(false);
      },
    );
  }, [projectId]);
  useEffect(load, [load]);
  const live = data?.some(busy);
  useEffect(() => {
    if (!live) return;
    const timer = window.setInterval(load, 30_000);
    return () => window.clearInterval(timer);
  }, [live, load]);
  return { data, error, loading, reload: load };
}

function Environments({ envs }: { envs: CiEnvironment[] }) {
  return (
    <div className="env-grid">
      {envs.map((e) => {
        const tone = ENV_TONE[e.state];
        return (
          <article key={e.environment} className={`env-tile ${tone}`}>
            <header>
              <strong>{e.environment}</strong>
              <span className={`ci-pill ${tone}`}>
                <StateIcon tone={tone} size={13} /> {ENV_LABEL[e.state]}
              </span>
            </header>
            <p>
              <code>{e.sha}</code> {e.ref && <span className="muted">{e.ref}</span>}
            </p>
            <p className="hint">
              {e.creator && <>by {e.creator} · </>}
              {ago(e.created_at)}
              {e.url && (
                <>
                  {" · "}
                  <a href={e.url} target="_blank" rel="noreferrer">
                    open <ExternalLink size={11} />
                  </a>
                </>
              )}
            </p>
            {e.description && tone === "bad" && <p className="hint ci-why">{e.description}</p>}
            {e.live && (
              <p className="hint">
                Still live: <code>{e.live.sha}</code> from {ago(e.live.created_at)}
              </p>
            )}
          </article>
        );
      })}
    </div>
  );
}

function RunRow({ r, projectId }: { r: CiRun; projectId?: string }) {
  const tone = RUN_TONE[r.state];
  return (
    <li className="run-row">
      <StateIcon tone={tone} />
      <span className="run-main">
        <span className="run-title">
          <strong>{r.workflow}</strong>
          {r.title && <span className="muted"> · {r.title}</span>}
        </span>
        <span className="hint">
          {r.branch} @ <code>{r.sha}</code>
          {r.actor && <> · {r.actor}</>} · {ago(r.started_at)}
          {r.duration_seconds !== null && <> · {duration(r.duration_seconds)}</>}
          {r.attempt > 1 && <> · attempt {r.attempt}</>}
        </span>
      </span>
      {projectId && r.state === "failure" && (
        <IncidentButton projectId={projectId} kind="ci_run" refId={String(r.id)} compact
          suggestedTitle={`CI failing: ${r.workflow} on ${r.branch ?? "a branch"}`}
          details={{ workflow: r.workflow, branch: r.branch, sha: r.sha, actor: r.actor, started_at: r.started_at, url: r.url }} />
      )}
      {r.url && (
        <a href={r.url} target="_blank" rel="noreferrer" className="icon-link" aria-label={`Open ${r.workflow} run on GitHub`}>
          <ExternalLink size={14} />
        </a>
      )}
    </li>
  );
}

/** One repository: environments, then the latest run of each workflow (and, in full, every recent run). */
export function RepoCi({ status, compact = false, projectId }: { status: CiStatus; compact?: boolean; projectId?: string }) {
  const [all, setAll] = useState(false);
  // Latest run per workflow, so a frequent scheduled job doesn't bury the deploy pipeline.
  // Runs come newest first, so keep each workflow's first one (a Map built from them keeps the last).
  const latest: CiRun[] = [];
  for (const r of status.runs) if (!latest.some((l) => l.workflow === r.workflow)) latest.push(r);
  const workflows = compact ? latest.slice(0, 4) : latest;
  const errors = Object.values(status.errors);
  return (
    <div className="stack repo-ci">
      {errors.map((e) => (
        <Alert key={e} kind="notice">
          {e}
        </Alert>
      ))}
      {status.environments.length > 0 && <Environments envs={status.environments} />}
      {!status.errors.deployments && status.environments.length === 0 && !compact && (
        <p className="hint">No deployments recorded. GitHub records them when a workflow job uses an environment.</p>
      )}
      {workflows.length > 0 && (
        <div className="stack" style={{ gap: "0.35rem" }}>
          <span className="ci-heading">Workflows</span>
          <ul className="run-list">
            {workflows.map((r) => (
              <RunRow key={r.id} r={r} projectId={projectId} />
            ))}
          </ul>
        </div>
      )}
      {!status.errors.runs && status.runs.length === 0 && (
        <p className="hint">No GitHub Actions runs yet.</p>
      )}
      {!compact && status.runs.length > latest.length && (
        <div className="stack" style={{ gap: "0.35rem" }}>
          <button type="button" className="link subtle" onClick={() => setAll(!all)}>
            {all ? "Hide" : "Show"} all {status.runs.length} recent runs
          </button>
          {all && (
            <ul className="run-list">
              {status.runs.map((r) => (
                <RunRow key={r.id} r={r} projectId={projectId} />
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

/** Overview card: what's deployed where, and how the pipelines are doing. */
export function DeploymentsCard({ projectId }: { projectId: string }) {
  const { data, loading, reload } = useCi(projectId);
  if (!data || data.length === 0) return null;
  return (
    <section className="card stack deployments-card">
      <div className="card-header">
        <h2 className="row" style={{ gap: "0.45rem" }}>
          <Rocket size={16} /> Deployments &amp; CI
        </h2>
        <div className="row" style={{ gap: "0.5rem" }}>
          <span className="hint">updated {ago(data[0].fetched_at)}</span>
          <button className="icon-btn" aria-label="Refresh" title="Refresh" onClick={reload} disabled={loading}>
            <RefreshCw size={15} className={loading ? "spin" : undefined} />
          </button>
        </div>
      </div>
      {data.map((s) => (
        <div key={s.connector_id} className="stack" style={{ gap: "0.6rem" }}>
          {data.length > 1 && (
            <span className="row repo-name">
              <LogoPlate kind="github" size="sm" /> <strong>{s.repo}</strong>
            </span>
          )}
          <RepoCi status={s} compact projectId={projectId} />
        </div>
      ))}
      <Link to={`/projects/${projectId}/connectors`} className="small">
        All runs and settings in Connectors
      </Link>
    </section>
  );
}
