import { AlertOctagon, BookOpen, Bug, Database, HelpCircle, Loader2, Mail, MessageSquare, Send, Siren, ThumbsUp, Wallet } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";

import { DeploymentsCard } from "./CiStatus";
import { api, atLeast, type Digest, type Overview, type Role } from "../api";
import { ChartCard, Kpi, Legend, StackedBarChart, fmtCompact, fmtDay, fmtInt, fmtMoney, fmtPct } from "./charts";
import LearningCards from "./LearningCards";
import Redacted from "./Redacted";
import { Alert, EmptyState } from "./ui";

const RANGES = [7, 30, 90] as const;
const SERIES = [
  { key: "chat", label: "Chat questions", color: "var(--series-1)" },
  { key: "debug", label: "Debug analyses", color: "var(--series-2)" },
];
const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const ACTIVITY: Record<string, string> = {
  import_confirmed: "imported a document",
  debug_run: "ran a debug analysis",
  chat_message: "asked the chatbot",
  incident_created: "opened an incident",
  incident_resolved: "resolved an incident",
  member_invited: "invited someone",
  invite_accepted: "joined the project",
  role_changed: "changed a role",
  budget_alert: "sent a budget alert",
  eval_started: "ran an evaluation",
};

const iso = (d: Date) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

function DigestCard({ projectId, data, onSubscribed }: { projectId: string; data: Overview; onSubscribed: (on: boolean) => void }) {
  const [digest, setDigest] = useState<Digest | null>(data.digest.latest);
  const [error, setError] = useState<string | null>(null);
  const { schedule } = data.digest;

  // Follow a digest that's still being prepared.
  useEffect(() => {
    if (digest?.status !== "generating") return;
    const timer = setInterval(() => api.digest(projectId, digest.id).then(setDigest, () => {}), 3000);
    return () => clearInterval(timer);
  }, [digest, projectId]);

  const preview = async () => {
    setError(null);
    try {
      setDigest(await api.previewDigest(projectId));
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const toggle = async () => {
    try {
      onSubscribed((await api.setDigest(projectId, !data.digest.subscribed)).subscribed);
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const c = digest?.content;
  const sections = [
    { key: "issues", label: "Issues raised" },
    { key: "decisions", label: "Decisions" },
    { key: "open_questions", label: "Still open" },
  ] as const;

  return (
    <section className="card stack">
      <div className="card-header">
        <div>
          <h2 className="row" style={{ gap: "0.45rem" }}>
            <Mail size={16} /> Weekly digest
          </h2>
          <p className="hint">
            Emailed {WEEKDAYS[schedule.weekday]}s at {String(schedule.hour).padStart(2, "0")}:00 ({schedule.timezone}):
            issues, decisions and open questions from the week's imports.
          </p>
        </div>
        <label className="switch">
          <input type="checkbox" checked={data.digest.subscribed} onChange={toggle} />
          <span>Email me</span>
        </label>
      </div>
      {error && <Alert kind="error">{error}</Alert>}
      {!digest ? (
        <p className="hint">No digest yet. The first one goes out after this project's first full week.</p>
      ) : digest.status === "generating" ? (
        <p className="muted row">
          <Loader2 size={15} className="spin" /> Reading this week's imports…
        </p>
      ) : digest.status === "error" ? (
        <Alert kind="error">The last digest failed. Try a preview again.</Alert>
      ) : c?.quiet ? (
        <p className="hint">
          {fmtDay(digest.period_start)} – {fmtDay(digest.period_end)}: a quiet week, nothing to report.
        </p>
      ) : (
        <div className="stack" style={{ gap: "0.6rem" }}>
          <span className="hint">
            {digest.kind === "preview" ? "Preview, week to date" : "Last digest"} · {fmtDay(digest.period_start)} –{" "}
            {fmtDay(digest.period_end)} · {c?.new_documents?.length ?? 0} new documents · {c?.questions ?? 0} questions
          </span>
          {sections.map(({ key, label }) =>
            c?.[key]?.length ? (
              <div key={key}>
                <strong className="small">{label}</strong>
                <ul style={{ margin: "0.25rem 0 0", paddingLeft: "1.1rem" }}>
                  {c[key]!.map((item, i) => (
                    <li key={i} className="small">
                      <Redacted text={item.text} /> <span className="muted">— {item.title}</span>
                    </li>
                  ))}
                </ul>
              </div>
            ) : null,
          )}
        </div>
      )}
      {data.role === "admin" && (
        <div>
          <button className="secondary sm" onClick={preview} disabled={digest?.status === "generating"}>
            <Send size={14} /> Email me a preview of this week
          </button>
        </div>
      )}
    </section>
  );
}

export default function OverviewPanel({ projectId, role }: { projectId: string; role: Role }) {
  const [days, setDays] = useState<(typeof RANGES)[number]>(30);
  const [data, setData] = useState<Overview | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const end = new Date();
    const start = new Date(end.getFullYear(), end.getMonth(), end.getDate() - days + 1);
    setLoading(true);
    api
      .overview(projectId, iso(start), iso(end))
      .then(setData, (e) => setError(e.message))
      .finally(() => setLoading(false));
  }, [projectId, days]);

  const daily = useMemo(() => new Map((data?.daily ?? []).map((d) => [d.date, d])), [data]);

  if (error) return <Alert kind="error">{error}</Alert>;
  if (!data) return <p className="muted">Loading…</p>;

  const cur = data.current;
  const prev = data.previous;
  const budget = data.budget;
  const share = budget.budget_usd ? budget.month_cost / budget.budget_usd : budget.token_budget ? budget.month_tokens / budget.token_budget : null;
  const canImport = atLeast(role, "member");

  return (
    <div className={loading ? "refetching" : undefined}>
      <div className="filters">
        <div className="segmented" role="group" aria-label="Date range">
          {RANGES.map((d) => (
            <button key={d} className={days === d ? "on" : ""} aria-pressed={days === d} onClick={() => setDays(d)}>
              {d} days
            </button>
          ))}
        </div>
        <span className="spacer" />
        <Link to={`/insights/usage?projects=${projectId}`} className="small">
          Usage & cost details
        </Link>
      </div>

      <div className="kpis">
        <Kpi icon={MessageSquare} label="Chat questions" value={fmtInt(cur.questions)} current={cur.questions} previous={prev.questions} hint="vs previous period" />
        <Kpi icon={Bug} label="Debug analyses" value={fmtInt(cur.debug_runs)} current={cur.debug_runs} previous={prev.debug_runs} />
        <Kpi
          icon={ThumbsUp}
          label="Helpful answers"
          value={fmtPct(cur.helpful_rate)}
          current={cur.helpful_rate}
          previous={prev.helpful_rate}
          higherIsBetter
          hint={`${cur.up + cur.down} ratings`}
        />
        <Kpi icon={Siren} label="Open incidents" value={fmtInt(data.incidents.open)} hint={data.incidents.open ? "needs attention" : "all clear"} />
        <Kpi
          icon={Wallet}
          label="Spend this month"
          value={fmtMoney(budget.month_cost)}
          hint={share !== null ? `${fmtPct(share)} of budget` : `${fmtCompact(budget.month_tokens)} tokens`}
        />
      </div>

      <DeploymentsCard projectId={projectId} />

      <ChartCard
        title="Questions per day"
        subtitle="Chat questions and debug analyses"
        table={
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>Day</th>
                  <th className="num">Chat</th>
                  <th className="num">Debug</th>
                </tr>
              </thead>
              <tbody>
                {data.daily.map((d) => (
                  <tr key={d.date}>
                    <td>{fmtDay(d.date)}</td>
                    <td className="num">{d.chat}</td>
                    <td className="num">{d.debug}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        }
      >
        <Legend items={SERIES} />
        <StackedBarChart
          days={data.daily.map((d) => d.date)}
          series={SERIES}
          values={(d, k) => (daily.get(d)?.[k as "chat" | "debug"] ?? 0)}
          format={fmtInt}
          integer
        />
      </ChartCard>

      <div className="dash-grid">
        <section className="card stack">
          <div className="card-header">
            <h2 className="row" style={{ gap: "0.45rem" }}>
              <Siren size={16} /> Open incidents
            </h2>
            <Link to="../incidents" className="small">
              All incidents
            </Link>
          </div>
          {data.incidents.items.length === 0 ? (
            <p className="hint">No open incidents.</p>
          ) : (
            <ul className="list">
              {data.incidents.items.map((i) => (
                <li key={i.id}>
                  <Link to={`../incidents/${i.id}`} className="list-item">
                    <AlertOctagon size={16} className={i.severity === "critical" || i.severity === "high" ? "check-fail" : "muted"} />
                    <span className="grow">
                      <Redacted text={i.title} />
                    </span>
                    {i.severity && <span className="badge">{i.severity}</span>}
                    <span className="hint nowrap">
                      {i.generation_status === "running" ? "building…" : `${i.events} events`}
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="card stack">
          <div>
            <h2 className="row" style={{ gap: "0.45rem" }}>
              <HelpCircle size={16} /> Knowledge gaps
            </h2>
            <p className="hint">
              Questions DevLens couldn't answer from this project's knowledge. Importing related chats or logs fixes them.
            </p>
          </div>
          {data.gaps.items.length === 0 ? (
            <p className="hint">None in this range.</p>
          ) : (
            <ul className="list">
              {data.gaps.items.map((g) => (
                <li key={g.run_id} className="list-item small">
                  <span className="grow">
                    <Redacted text={g.question} />
                  </span>
                  <span className="hint nowrap">{new Date(g.created_at).toLocaleDateString()}</span>
                </li>
              ))}
            </ul>
          )}
          <div className="row spread">
            <span className="hint">
              {data.gaps.count} unanswered · {data.gaps.uncited_chat_answers} chat answers without sources
            </span>
            {canImport && (
              <Link to="../import" className="small">
                Import knowledge
              </Link>
            )}
          </div>
        </section>

        <LearningCards projectId={projectId} role={role} />

        <section className="card stack">
          <div className="card-header">
            <h2 className="row" style={{ gap: "0.45rem" }}>
              <Database size={16} /> Knowledge
            </h2>
            <Link to="../knowledge" className="small">
              Browse
            </Link>
          </div>
          {data.knowledge.documents === 0 ? (
            <EmptyState icon={BookOpen} title="No knowledge yet">
              {canImport ? <Link to="../import">Import your first chat or log</Link> : <p>Ask a member to import chats or logs.</p>}
            </EmptyState>
          ) : (
            <>
              <p>
                <strong>{fmtInt(data.knowledge.documents)}</strong> documents ·{" "}
                <strong>{fmtInt(data.knowledge.chunks)}</strong> searchable passages
              </p>
              <div className="chips">
                {data.knowledge.by_type.map((t) => (
                  <span key={t.source_type} className="badge">
                    {t.count} {t.source_type}
                  </span>
                ))}
              </div>
              {data.knowledge.last_import && (
                <span className="hint">Last import {new Date(data.knowledge.last_import).toLocaleString()}</span>
              )}
            </>
          )}
        </section>

        <DigestCard
          projectId={projectId}
          data={data}
          onSubscribed={(on) => setData((d) => (d ? { ...d, digest: { ...d.digest, subscribed: on } } : d))}
        />
      </div>

      {data.activity.length > 0 && (
        <section className="card stack" style={{ marginTop: "1rem" }}>
          <h2>Recent activity</h2>
          <ul className="list">
            {data.activity.map((a, i) => (
              <li key={i} className="row small">
                <strong>{a.user}</strong> <span className="muted">{ACTIVITY[a.action] ?? a.action.replace(/_/g, " ")}</span>
                <span className="spacer" style={{ flex: 1 }} />
                <span className="hint">{new Date(a.created_at).toLocaleString()}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
