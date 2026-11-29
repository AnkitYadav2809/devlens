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
import { useEffect, useRef, useState } from "react";

import { api, type FixFailure, type FixRequest, type FixRun, type FixStage } from "../api";
import { Dialog, DialogHeader } from "./Dialog";
import Redacted from "./Redacted";
import { Alert } from "./ui";

type Source = { kind: "chat_message" | "debug_run"; id: string };

const ACTIVE: FixStage[] = ["checks", "checks_passed", "merged"];

/** "Propose fix (PR)": drafts a change from this answer and follows it to a merged, deployed fix. */
export function FixButton({ projectId, source, compact = false }: { projectId: string; source: Source; compact?: boolean }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button onClick={() => setOpen(true)} title="Draft a code change from this answer as a pull request, for you to review">
        <GitPullRequest size={14} /> {compact ? "Fix" : "Propose fix (PR)"}
      </button>
      {open && <FixDialog projectId={projectId} source={source} onClose={() => setOpen(false)} />}
    </>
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

function Timeline({ fix }: { fix: FixRequest }) {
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
    </ol>
  );
}

function FixDialog({ projectId, source, onClose }: { projectId: string; source: Source; onClose: () => void }) {
  const [fix, setFix] = useState<FixRequest | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [title, setTitle] = useState("");
  const [autoMerge, setAutoMerge] = useState(false);
  const [busy, setBusy] = useState(false);
  const started = useRef(false);

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    api.proposeFix(projectId, source).then(setFix, (e) => setError((e as Error).message));
  }, [projectId, source]);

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
        {fix?.status === "done" && fix.result?.stage && <Timeline fix={fix} />}
      </div>
    </Dialog>
  );
}
