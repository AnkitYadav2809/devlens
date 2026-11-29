import {
  AlertTriangle,
  Bot,
  CheckCircle2,
  ChevronRight,
  CircleSlash,
  ExternalLink,
  FileText,
  Loader2,
  ShieldCheck,
  ShieldQuestion,
} from "lucide-react";

import { atLeast, type DebugResult, type DocumentSummary, type Feedback, type Role } from "../api";
import AgentSteps from "./AgentSteps";
import FeedbackButtons from "./FeedbackButtons";
import { FixButton } from "./FixPullRequest";
import { IncidentButton } from "./IncidentButton";
import { PostmortemButton } from "./PostmortemButton";
import { IssueButton, useIssueLinks } from "./Issues";
import Redacted from "./Redacted";

const STATUS: Record<string, { text: string; icon: typeof CheckCircle2 }> = {
  supported: { text: "Evidence-backed findings", icon: CheckCircle2 },
  insufficient_evidence: { text: "Not enough evidence in this project's knowledge to answer.", icon: CircleSlash },
  error: { text: "The model failed or timed out. Try again, or use a smaller model.", icon: AlertTriangle },
  abandoned: { text: "This run was interrupted before it finished.", icon: AlertTriangle },
  running: { text: "Still running…", icon: Loader2 },
};

function List({ title, items }: { title: string; items: string[] }) {
  if (!items.length) return null;
  return (
    <section>
      <h3>{title}</h3>
      <ul>
        {items.map((item, i) => (
          <li key={i}>
            <Redacted text={item} />
          </li>
        ))}
      </ul>
    </section>
  );
}

export default function Report({
  result,
  documents,
  projectId,
  feedback,
  role,
}: {
  result: DebugResult;
  documents: DocumentSummary[];
  projectId?: string;
  feedback?: Feedback;
  /** Members and admins can file issues from the report. */
  role?: Role;
}) {
  const canFile = Boolean(projectId && role && atLeast(role, "member") && result.report && result.run_id);
  const { links, add } = useIssueLinks(projectId ?? "", "debug_run", canFile ? result.run_id : null);
  const titles = new Map(documents.map((d) => [d.id, d.title]));
  const urls = new Map(documents.map((d) => [d.id, d.url]));
  const report = result.report;
  const status = STATUS[result.status] ?? { text: result.status, icon: AlertTriangle };
  const Icon = status.icon;

  return (
    <div className="report">
      <p className={`status-line status-${result.status}`}>
        <Icon size={18} className={result.status === "running" ? "spin" : undefined} />
        {status.text}
      </p>
      {result.mode === "investigate" && result.steps && result.steps.length > 0 && (
        <details className="steps-summary agent-trace">
          <summary>
            <ChevronRight size={13} /> <Bot size={13} /> How it investigated: {result.steps.length} step
            {result.steps.length === 1 ? "" : "s"}
          </summary>
          <AgentSteps steps={result.steps} />
        </details>
      )}
      {report && (
        <>
          <p>
            <Redacted text={report.summary} />
          </p>

          <h3>Likely causes</h3>
          {report.likely_causes.map((c, i) => (
            <article key={i} className="cause">
              <header>
                <strong className="grow">
                  <Redacted text={c.cause} />
                </strong>
                {c.claim_check === "supported" && (
                  <span className="badge ok">
                    <ShieldCheck size={12} /> Claim verified
                  </span>
                )}
                {c.claim_check === "unchecked" && (
                  <span className="badge warn">
                    <ShieldQuestion size={12} /> Unchecked
                  </span>
                )}
                {canFile && (
                  <IssueButton projectId={projectId!} source={{ kind: "debug_run", id: result.run_id, item: i }} links={links} onCreated={add} compact label="Create an issue for this cause" />
                )}
                <span className="confidence" title="Model confidence">
                  <span className="bar">
                    <span style={{ width: `${Math.round(c.confidence * 100)}%` }} />
                  </span>
                  {Math.round(c.confidence * 100)}%
                </span>
              </header>
              <p className="muted">
                <Redacted text={c.explanation} />
              </p>
              {c.evidence.map((ref, j) => (
                <blockquote key={j}>
                  <Redacted text={ref.excerpt} />
                  <cite>
                    <FileText size={12} /> {titles.get(ref.document_id) ?? ref.title ?? ref.document_id}
                    {urls.get(ref.document_id) && (
                      <a href={urls.get(ref.document_id)!} target="_blank" rel="noreferrer">
                        <ExternalLink size={12} /> open
                      </a>
                    )}
                  </cite>
                </blockquote>
              ))}
            </article>
          ))}

          <List title="Suggested fixes" items={report.suggested_fixes} />
          <List title="How to verify" items={report.verification_steps} />
          <List title="Limitations" items={report.limitations} />
        </>
      )}
      {projectId && result.run_id && result.status !== "running" && (
        <div className="actions">
          <span className="hint" style={{ alignSelf: "center", marginLeft: "0.4rem" }}>
            Was this analysis helpful?
          </span>
          <FeedbackButtons projectId={projectId} targetType="debug_run" targetId={result.run_id} initial={feedback} />
          {canFile && (
            <IssueButton projectId={projectId} source={{ kind: "debug_run", id: result.run_id, item: -1 }} links={links} onCreated={add} label="Create issue from report" />
          )}
          {canFile && result.status === "supported" && (
            <>
              <FixButton projectId={projectId} source={{ kind: "debug_run", id: result.run_id }} />
              <PostmortemButton projectId={projectId} source={{ kind: "debug_run", id: result.run_id }} />
            </>
          )}
          {canFile && (
            <IncidentButton projectId={projectId} kind="debug_run" refId={result.run_id}
              suggestedTitle={result.report?.summary ?? undefined} />
          )}
        </div>
      )}
    </div>
  );
}
