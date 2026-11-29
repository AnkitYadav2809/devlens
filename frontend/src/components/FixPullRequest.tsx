import {
  CheckCircle2,
  Circle,
  ExternalLink,
  GitMerge,
  GitPullRequest,
  Loader2,
  Rocket,
  ShieldCheck,
  X,
  XCircle,
} from "lucide-react";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";

import { api, type FixFailure, type FixRequest, type FixRun, type FixStage } from "../api";
import { Dialog, DialogHeader } from "./Dialog";
import { IncidentButton } from "./IncidentButton";
import { PostmortemButton } from "./PostmortemButton";
import Redacted from "./Redacted";
import { Alert } from "./ui";

type Source = { kind: "chat_message" | "debug_run"; id: string };

const ACTIVE: FixStage[] = ["checks", "checks_passed", "merged"];

// --- The project's fixes, shared by every Fix button and the Fixes list -------------------------
// One request per project, refreshed when a dialog changes something or closes.

type Store = { list: FixRequest[]; loaded: boolean; listeners: Set<() => void> };
const stores = new Map<string, Store>();

function store(projectId: string): Store {
  let s = stores.get(projectId);
  if (!s) {
    s = { list: [], loaded: false, listeners: new Set() };
    stores.set(projectId, s);
  }
  return s;
}

function emit(s: Store) {
  s.list = [...s.list];
  s.listeners.forEach((l) => l());
}

export function refreshFixes(projectId: string) {
  const s = store(projectId);
  api.fixes(projectId).then(
    (list) => {
      s.list = list;
      s.loaded = true;
      emit(s);
    },
    () => {},
  );
}

function upsertFix(projectId: string, fix: FixRequest) {
  const s = store(projectId);
  const rest = s.list.filter((f) => f.action_id !== fix.action_id);
  s.list = [fix, ...rest].sort((a, b) => (b.created_at ?? "").localeCompare(a.created_at ?? ""));
  emit(s);
}

export function useFixes(projectId: string): FixRequest[] {
  const s = store(projectId);
  useEffect(() => {
    if (!s.loaded) {
      s.loaded = true; // one fetch, however many buttons ask
      refreshFixes(projectId);
    }
  }, [projectId, s]);
  const list = useSyncExternalStore(
    (listener) => {
      s.listeners.add(listener);
      return () => s.listeners.delete(listener);
    },
    () => s.list,
  );
  // While any fix is still moving (drafting, checks, deploy), keep the chips current.
  const moving = list.some(isActive);
  useEffect(() => {
    if (!moving) return;
    const timer = setInterval(() => refreshFixes(projectId), 15_000);
    return () => clearInterval(timer);
  }, [moving, projectId]);
  return list;
}

export function isActive(fix: FixRequest): boolean {
  return ["drafting", "pending", "approved"].includes(fix.status)
    || (fix.status === "done" && ACTIVE.includes(fix.result?.stage as FixStage));
}

/** A few words for where a fix has got to. */
export function fixLabel(fix: FixRequest): string {
  const pr = fix.result?.pr_number ? `PR #${fix.result.pr_number}` : "PR";
  switch (fix.status) {
    case "drafting": return "Drafting fix…";
    case "pending": return "Fix ready to review";
    case "approved": return "Opening pull request…";
    case "rejected": return "Fix rejected";
    case "expired": return "Fix expired";
    case "failed": return fix.result?.reason === "not_code" ? "Not a code change" : "Fix not drafted";
  }
  const stage: Partial<Record<FixStage, string>> = {
    checks: "checks running", checks_passed: "ready to merge", checks_failed: "checks failed",
    no_checks: "no checks ran", merge_blocked: "merge blocked", merged: "deploying",
    merged_no_runs: "merged", deployed: "deployed", deploy_failed: "deploy failed", closed: "closed",
  };
  if (fix.result?.regression) return `${pr} · error back`;
  const said = stage[fix.result?.stage as FixStage];
  return said ? `${pr} · ${said}` : pr;
}

function tone(fix: FixRequest): "ok" | "warn" | "busy" | "" {
  const stage = fix.result?.stage;
  if (fix.result?.regression) return "warn";
  if (stage === "deployed" || stage === "merged_no_runs") return "ok";
  if (fix.status === "failed" || ["checks_failed", "deploy_failed", "merge_blocked", "no_checks"].includes(stage ?? "")) return "warn";
  return isActive(fix) ? "busy" : "";
}

/**
 * "Propose fix (PR)": drafts a change from this answer and follows it to a merged, deployed fix.
 * Once an answer has a fix, the button shows where it's got to and reopens it.
 */
export function FixButton({ projectId, source, compact = false }: { projectId: string; source: Source; compact?: boolean }) {
  const [open, setOpen] = useState(false);
  const existing = useFixes(projectId).find((f) => f.payload.source_id === source.id);
  return (
    <>
      {existing ? (
        <button
          onClick={() => setOpen(true)}
          className={`fix-chip ${tone(existing)}`}
          title="Open this answer's fix pull request"
        >
          {isActive(existing) ? <Loader2 size={13} className="spin" /> : <GitPullRequest size={14} />} {fixLabel(existing)}
        </button>
      ) : (
        <button onClick={() => setOpen(true)} title="Draft a code change from this answer as a pull request, for you to review">
          <GitPullRequest size={14} /> {compact ? "Fix" : "Propose fix (PR)"}
        </button>
      )}
      {open && (
        <FixDialog
          projectId={projectId}
          source={source}
          existingId={existing?.action_id}
          onClose={() => {
            setOpen(false);
            refreshFixes(projectId);
          }}
        />
      )}
    </>
  );
}

/** Every fix pull request in the project, newest first, each reopening its dialog. */
export function FixesList({ projectId }: { projectId: string }) {
  const fixes = useFixes(projectId);
  const [open, setOpen] = useState<FixRequest | null>(null);
  if (!fixes.length) return null;
  return (
    <section className="card stack">
      <div className="row" style={{ gap: "0.5rem" }}>
        <GitPullRequest size={17} />
        <div className="grow">
          <h2>Fix pull requests</h2>
          <p className="hint">Proposed from Chat answers and Debug reports. Open one to review it or follow its checks and deploy.</p>
        </div>
      </div>
      <ul className="list">
        {fixes.map((f) => (
          <li key={f.action_id} className="row fix-list-item">
            <span className={`fix-chip static ${tone(f)}`}>{fixLabel(f)}</span>
            <span className="grow">
              <Redacted text={f.payload.title || (f.status === "drafting" ? "Drafting…" : "Fix")} />
              <span className="muted small">
                {" "}· {f.payload.source_kind === "debug_run" ? "from Debug" : "from Chat"}
                {f.created_at ? ` · ${new Date(f.created_at).toLocaleString()}` : ""}
              </span>
            </span>
            {f.result?.pr_url && (
              <a href={f.result.pr_url} target="_blank" rel="noreferrer" className="small">GitHub <ExternalLink size={12} /></a>
            )}
            <button className="secondary" onClick={() => setOpen(f)}>Open</button>
          </li>
        ))}
      </ul>
      {open && (
        <FixDialog
          projectId={projectId}
          source={{ kind: open.payload.source_kind ?? "chat_message", id: open.payload.source_id ?? "" }}
          existingId={open.action_id}
          onClose={() => {
            setOpen(null);
            refreshFixes(projectId);
          }}
        />
      )}
    </section>
  );
}

function DiffView({ diff }: { diff: string }) {
  return (
    <pre className="diff" aria-label="Proposed change">
      {diff.split("\n").map((line, i) => {
        const kind = line.startsWith("+++") || line.startsWith("---") ? "file"
          : line.startsWith("@@") ? "hunk" : line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : "";
        return (
          <span key={i} className={kind}>
            <Redacted text={line || " "} />
            {"\n"}
          </span>
        );
      })}
    </pre>
  );
}

function Runs({ runs }: { runs?: FixRun[] }) {
  if (!runs?.length) return null;
  return (
    <ul className="fix-runs">
      {runs.map((r, i) => (
        <li key={i}>
          <span className={`badge ${r.state === "success" ? "ok" : r.state === "failure" ? "warn" : ""}`}>{r.state}</span>{" "}
          <a href={r.url} target="_blank" rel="noreferrer">{r.workflow}</a>
        </li>
      ))}
    </ul>
  );
}

function Failures({ failures }: { failures?: FixFailure[] }) {
  if (!failures?.length) return null;
  return (
    <div className="stack">
      {failures.map((f, i) => (
        <details key={i} open={i === 0} className="fix-failure">
          <summary>
            <XCircle size={14} /> {f.workflow}
            {f.job ? ` / ${f.job}` : ""}
            {f.step ? `: ${f.step}` : ""}
            {f.url && (
              <a href={f.url} target="_blank" rel="noreferrer" className="fix-ext">
                log <ExternalLink size={12} />
              </a>
            )}
          </summary>
          <pre className="preview">
            <Redacted text={f.tail} />
          </pre>
        </details>
      ))}
      <p className="hint">The failed logs are added to this project's knowledge, so you can ask about them next.</p>
    </div>
  );
}

type StepState = "done" | "active" | "failed" | "todo";

function Step({ state, icon: Icon, title, children }: { state: StepState; icon: typeof Circle; title: string; children?: React.ReactNode }) {
  const Mark = state === "done" ? CheckCircle2 : state === "failed" ? XCircle : state === "active" ? Loader2 : Circle;
  return (
    <li className={`fix-step ${state}`}>
      <Mark size={16} className={state === "active" ? "spin" : undefined} />
      <div className="stack" style={{ gap: "0.35rem" }}>
        <strong>
          <Icon size={14} /> {title}
        </strong>
        {children}
      </div>
    </li>
  );
}

function Timeline({ projectId, fix }: { projectId: string; fix: FixRequest }) {
  const r = fix.result ?? {};
  const stage = r.stage!;
  const checks: StepState =
    stage === "checks" ? "active" : stage === "checks_failed" || stage === "no_checks" ? "failed" : "done";
  const merged: StepState = ["merged", "merged_no_runs", "deployed", "deploy_failed"].includes(stage)
    ? "done" : stage === "checks_passed" ? "active" : stage === "merge_blocked" ? "failed" : "todo";
  const deploy: StepState = stage === "deployed" ? "done" : stage === "deploy_failed" ? "failed"
    : stage === "merged" ? "active" : "todo";
  return (
    <ol className="fix-timeline">
      <Step state="done" icon={GitPullRequest} title={`Pull request #${r.pr_number} opened`}>
        <span className="hint">
          Branch <code>{r.branch}</code>.{" "}
          <a href={r.pr_url} target="_blank" rel="noreferrer">Open on GitHub <ExternalLink size={12} /></a>
        </span>
      </Step>
      <Step state={checks} icon={ShieldCheck} title={
        stage === "checks" ? "Checks running on the pull request" : checks === "failed"
          ? (stage === "no_checks" ? "No checks ran" : "Checks failed: not merged") : "All checks passed"}>
        <Runs runs={r.runs} />
        {stage === "checks_failed" && <Failures failures={r.failures} />}
      </Step>
      <Step state={merged} icon={GitMerge} title={
        merged === "done" ? (r.merged_by === "devlens" ? "Merged automatically (checks passed)" : "Merged")
          : stage === "checks_passed" ? "Waiting for someone to merge it on GitHub"
            : stage === "merge_blocked" ? "GitHub didn't merge it" : r.auto_merge ? "Merge when checks pass" : "Merge (by you, on GitHub)"} />
      <Step state={deploy} icon={Rocket} title={
        stage === "deployed" ? "Deploy runs passed" : stage === "deploy_failed" ? "Deploy failed after the merge"
          : stage === "merged" ? "Following the runs on the merge commit" : stage === "merged_no_runs" ? "No deploy ran" : "Deploy"}>
        <Runs runs={r.deploy_runs} />
        {stage === "deploy_failed" && <Failures failures={r.failures} />}
      </Step>
      {r.detail && <Alert kind={stage === "deployed" ? "notice" : "error"}>{r.detail}</Alert>}
      <li className="fix-postmortem">
        <span className="hint">Track it with the team: an incident that this fix keeps up to date.</span>
        <IncidentButton projectId={projectId} kind="fix" refId={fix.action_id} suggestedTitle={fix.payload.title} />
      </li>
      {["deployed", "merged_no_runs", "merged"].includes(stage) && (
        <li className="fix-postmortem">
          <span className="hint">Fixed? Record it, so the next similar problem starts from here.</span>
          <PostmortemButton projectId={projectId} source={{ kind: "fix", id: fix.action_id }} />
        </li>
      )}
    </ol>
  );
}

function FixDialog({
  projectId,
  source,
  existingId,
  onClose,
}: {
  projectId: string;
  source: Source;
  /** Reopen this fix instead of proposing a new one. */
  existingId?: string;
  onClose: () => void;
}) {
  const [fix, setFixState] = useState<FixRequest | null>(null);
  const [reused, setReused] = useState(false);
  // Every fix proposed from this answer, newest first, to switch between them.
  const siblings = useFixes(projectId).filter((f) => source.id && f.payload.source_id === source.id);
  // Every update also refreshes the shared list, so buttons show the latest state.
  const setFix = (f: FixRequest) => {
    setFixState(f);
    upsertFix(projectId, f);
  };
  const [error, setError] = useState<string | null>(null);
  const [title, setTitle] = useState("");
  const [autoMerge, setAutoMerge] = useState(false);
  const [busy, setBusy] = useState(false);
  const started = useRef(false);

  const propose = () => {
    setFixState(null);
    setTitle("");
    setAutoMerge(false);
    setError(null);
    api.proposeFix(projectId, source).then((f) => {
      setReused(Boolean(f.existing));
      setFix(f);
    }, (e) => setError((e as Error).message));
  };

  const show = (id: string) => {
    if (id === fix?.action_id) return;
    setReused(false);
    setTitle("");
    setAutoMerge(false);
    setError(null);
    api.fixStatus(projectId, id).then(setFix, (e) => setError((e as Error).message));
  };

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    if (existingId) api.fixStatus(projectId, existingId).then(setFix, (e) => setError((e as Error).message));
    else propose();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, existingId]);

  useEffect(() => {
    if (fix?.payload.title && !title) setTitle(fix.payload.title);
  }, [fix, title]);

  // Follow it: quickly while drafting or opening, every 10 s while checks and deploys run.
  const following = fix && (fix.status === "drafting" || fix.status === "approved"
    || (fix.status === "done" && ACTIVE.includes(fix.result?.stage as FixStage)));
  useEffect(() => {
    if (!fix || !following) return;
    const t = setTimeout(
      () => api.fixStatus(projectId, fix.action_id).then(setFix, () => {}),
      fix.status === "done" ? 10_000 : 3_000,
    );
    return () => clearTimeout(t);
  }, [fix, following, projectId]);

  const decide = async (approve: boolean) => {
    if (!fix) return;
    setBusy(true);
    setError(null);
    try {
      setFix(approve
        ? await api.approveFix(projectId, fix.action_id, { title, auto_merge: autoMerge })
        : await api.rejectAction(projectId, fix.action_id) as unknown as FixRequest);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const target = fix?.payload.target;
  return (
    <Dialog label="Propose a fix" onClose={onClose}>
      <DialogHeader title="Propose a fix as a pull request" onClose={onClose} />
      <div className="stack fix-dialog">
        {siblings.length > 1 && (
          <div className="fix-siblings" role="tablist" aria-label="Fixes for this answer">
            {siblings.map((f, i) => (
              <button
                key={f.action_id}
                role="tab"
                aria-selected={f.action_id === fix?.action_id}
                className={`fix-sibling ${f.action_id === fix?.action_id ? "on" : ""}`}
                onClick={() => show(f.action_id)}
                title={f.created_at ? new Date(f.created_at).toLocaleString() : undefined}
              >
                {i === 0 ? "Latest" : `Earlier ${i}`}: {fixLabel(f)}
              </button>
            ))}
          </div>
        )}
        {reused && (
          <Alert kind="notice">
            This answer already has a fix in progress, so here it is instead of starting a second one.
          </Alert>
        )}
        {error && <Alert kind="error">{error}</Alert>}
        {!fix && !error && (
          <p className="hint row" style={{ gap: "0.4rem" }}><Loader2 size={14} className="spin" /> Starting…</p>
        )}
        {fix?.status === "drafting" && (
          <p className="hint row" style={{ gap: "0.4rem" }}>
            <Loader2 size={14} className="spin" /> Reading the files from {target?.where || "GitHub"} and drafting the smallest
            change (a few minutes on a local model). You can close this; it keeps going.
          </p>
        )}
        {fix?.status === "failed" && (
          fix.result?.reason === "not_code" ? (
            <Alert kind="notice">
              <strong>This isn't a code change.</strong>{" "}
              <Redacted text={fix.result?.detail ?? ""} />
            </Alert>
          ) : (
            <Alert kind="error">
              No pull request was proposed. <Redacted text={fix.result?.detail ?? ""} />
            </Alert>
          )
        )}
        {fix?.status === "pending" && (
          <>
            <p className="hint">
              Review the change. Approving opens a pull request on a new branch of <b>{target?.where}</b>; nothing
              touches <code>{fix.payload.base_branch}</code> unless it's merged. Drafted from a redacted view of the
              code, checked against the real files.
            </p>
            {fix.payload.summary && <p><Redacted text={fix.payload.summary} /></p>}
            {fix.payload.note && <Alert kind="notice"><Redacted text={fix.payload.note} /></Alert>}
            <label>
              Pull request title
              <input value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} />
            </label>
            {fix.payload.diff && <DiffView diff={fix.payload.diff} />}
            <label className={`option-toggle ${autoMerge ? "on" : ""}`}>
              <input type="checkbox" role="switch" checked={autoMerge} onChange={(e) => setAutoMerge(e.target.checked)} />
              <span className="option-switch" aria-hidden="true" />
              <span className="option-text">
                <span className="option-title"><GitMerge size={15} /> Merge automatically when every check passes</span>
                <span className="hint">
                  Squash-merges only the commit whose checks passed. Never merges if a check fails or none run. Then
                  DevLens follows the deploy and brings back its logs if it fails.
                </span>
              </span>
            </label>
            <div className="row spread">
              <button className="ghost" onClick={() => decide(false)} disabled={busy}><X size={15} /> Reject</button>
              <button onClick={() => decide(true)} disabled={busy || title.trim().length < 3}>
                {busy ? <Loader2 size={15} className="spin" /> : <GitPullRequest size={15} />} Approve and open pull request
              </button>
            </div>
          </>
        )}
        {fix?.status === "approved" && (
          <p className="hint row" style={{ gap: "0.4rem" }}><Loader2 size={14} className="spin" /> Opening the pull request…</p>
        )}
        {fix?.status === "rejected" && <Alert kind="notice">Rejected. Nothing was changed.</Alert>}
        {fix?.status === "expired" && <Alert kind="notice">This proposal expired without a decision.</Alert>}
        {fix?.status === "done" && fix.result?.stage && <Timeline projectId={projectId} fix={fix} />}
        {fix && !isActive(fix) && source.id && (
          <div className="row spread fix-again">
            <span className="hint">This fix is finished. You can ask for a new one from the same answer.</span>
            <button className="secondary" onClick={propose}>
              <GitPullRequest size={15} /> Propose another fix
            </button>
          </div>
        )}
      </div>
    </Dialog>
  );
}
