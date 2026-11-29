import { AlertTriangle, ExternalLink, Lightbulb, Repeat } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { api, atLeast, type Learning, type Role } from "../api";
import { PostmortemButton } from "./PostmortemButton";
import Redacted from "./Redacted";

function ago(iso: string) {
  const days = Math.round((Date.now() - new Date(iso).getTime()) / 86_400_000);
  return days <= 0 ? "today" : days === 1 ? "yesterday" : `${days} days ago`;
}

/**
 * What DevLens learned from how the project is used: problems debugged again and again (write
 * them down once), deployed fixes whose error came back, and what to connect or import next.
 */
export default function LearningCards({ projectId, role }: { projectId: string; role: Role }) {
  const [data, setData] = useState<Learning | null>(null);
  useEffect(() => {
    api.learning(projectId).then(setData, () => setData(null));
  }, [projectId]);
  if (!data) return null;
  const member = atLeast(role, "member");

  return (
    <>
      {data.regressions.length > 0 && (
        <section className="card stack learning-card learning-alert">
          <h2 className="row" style={{ gap: "0.45rem" }}>
            <AlertTriangle size={16} /> Possible regressions
          </h2>
          <p className="hint">A deployed fix's error showed up again in a CI failure log.</p>
          <ul className="list">
            {data.regressions.map((r) => (
              <li key={r.action_id} className="learning-item small">
                <span>
                  <b>{r.title || "A fix"}</b>
                  {r.pr_url && (
                    <>
                      {" "}(<a href={r.pr_url} target="_blank" rel="noreferrer">PR #{r.pr_number}</a>)
                    </>
                  )}
                  , {ago(r.seen_at)}
                </span>
                <code className="small">
                  <Redacted text={r.signature} />
                </code>
                {r.url && (
                  <a href={r.url} target="_blank" rel="noreferrer" className="small">
                    The failing run <ExternalLink size={11} />
                  </a>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}

      <section className="card stack learning-card">
        <div>
          <h2 className="row" style={{ gap: "0.45rem" }}>
            <Repeat size={16} /> Recurring problems
          </h2>
          <p className="hint">The same problem debugged more than once in the last 60 days. Write it down once: then "Seen before" answers it in a second.</p>
        </div>
        {data.recurring.length === 0 ? (
          <p className="hint">Nothing has come up twice yet.</p>
        ) : (
          <ul className="list">
            {data.recurring.slice(0, 5).map((c) => (
              <li key={c.run_ids[0]} className="learning-item small">
                <span className="row" style={{ gap: "0.4rem" }}>
                  <span className="badge warn">{c.times}×</span>
                  <span className="grow">
                    <Redacted text={c.examples[0]} />
                  </span>
                </span>
                <span className="hint">
                  Last {ago(c.latest_at)}
                  {c.unanswered ? ` · ${c.unanswered} without an answer` : ""}
                </span>
                <span className="row" style={{ gap: "0.4rem" }}>
                  {c.postmortem ? (
                    <Link to={`../postmortems/${c.postmortem.id}`} className="small">
                      Covered by: {c.postmortem.title}
                    </Link>
                  ) : c.best_run_id && member ? (
                    <PostmortemButton projectId={projectId} source={{ kind: "debug_run", id: c.best_run_id }} />
                  ) : (
                    <span className="hint">No verified analysis yet: import what's missing so the next run can answer it.</span>
                  )}
                  {c.best_run_id && (
                    <Link to={`../debug?run=${c.best_run_id}`} className="small">
                      Open the analysis
                    </Link>
                  )}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>

      {data.gap_suggestions.length > 0 && (
        <section className="card stack learning-card">
          <div>
            <h2 className="row" style={{ gap: "0.45rem" }}>
              <Lightbulb size={16} /> What to add next
            </h2>
            <p className="hint">From the questions DevLens couldn't answer in the last 30 days.</p>
          </div>
          <ul className="list">
            {data.gap_suggestions.map((g) => (
              <li key={g.key} className="learning-item small">
                <span className="row" style={{ gap: "0.4rem" }}>
                  <b className="grow">{g.title}</b>
                  <span className="hint nowrap">
                    {g.questions} question{g.questions === 1 ? "" : "s"}
                  </span>
                </span>
                <span className="hint">{g.why}</span>
                {g.examples[0] && (
                  <span className="hint learning-example">
                    e.g. <Redacted text={g.examples[0]} />
                  </span>
                )}
                {member && (
                  <Link to={`../${g.action}`} className="small">
                    {g.action === "connectors" ? "Open Connectors" : "Import knowledge"}
                  </Link>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}
