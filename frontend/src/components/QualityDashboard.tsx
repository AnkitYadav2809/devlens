import { Bug, MessageSquare, Star, ThumbsDown, ThumbsUp } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";

import { api, type QualityInsights } from "../api";
import { FilterBar, useInsightFilters } from "../pages/InsightsPage";
import { BarList, ChartCard, Kpi, LineChart, daysBetween, fmtInt, fmtPct } from "./charts";
import EvalSection from "./EvalSection";
import Redacted from "./Redacted";
import { Alert, EmptyState } from "./ui";

export const REASON_LABEL: Record<string, string> = {
  wrong: "Wrong answer",
  not_grounded: "Not backed by sources",
  incomplete: "Incomplete",
  privacy: "Privacy concern",
  other: "Other",
  unspecified: "No reason given",
};

export default function QualityDashboard() {
  const { filters } = useInsightFilters();
  const [data, setData] = useState<QualityInsights | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const key = JSON.stringify({ ...filters, feature: undefined, model: undefined, user_id: undefined });

  useEffect(() => {
    setLoading(true);
    setError(null);
    api
      .quality(filters)
      .then(setData, (e) => setError(e.message))
      .finally(() => setLoading(false));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  const days = useMemo(() => (data ? daysBetween(data.range.start, data.range.end) : []), [data]);
  const byDay = useMemo(() => new Map((data?.daily ?? []).map((d) => [d.date, d])), [data]);

  return (
    <>
      <FilterBar />
      {error && <Alert kind="error">{error}</Alert>}
      {!data ? (
        !error && <p className="muted">Loading…</p>
      ) : (
        <div className={loading ? "refetching" : undefined}>
          <div className="kpis">
            <Kpi
              icon={ThumbsUp}
              label="Helpful answers"
              value={fmtPct(data.totals.up_rate)}
              current={data.totals.up_rate}
              previous={data.previous.up_rate}
              higherIsBetter
              hint="share of thumbs up"
            />
            <Kpi icon={Star} label="Ratings" value={fmtInt(data.totals.ratings)} current={data.totals.ratings} previous={data.previous.up + data.previous.down} hint="vs previous period" />
            <Kpi icon={ThumbsDown} label="Thumbs down" value={fmtInt(data.totals.down)} current={data.totals.down} previous={data.previous.down} higherIsBetter={false} />
            {data.by_target.map((t) => (
              <Kpi
                key={t.target_type}
                icon={t.target_type === "chat_message" ? MessageSquare : Bug}
                label={t.target_type === "chat_message" ? "Chat helpful" : "Debug helpful"}
                value={fmtPct(t.up_rate)}
                hint={`${t.up + t.down} ratings`}
              />
            ))}
          </div>

          {data.totals.ratings === 0 ? (
            <EmptyState icon={ThumbsDown} title="No ratings in this range">
              <p>Use the thumbs up and down under chat answers and debug reports. Ratings show up here.</p>
            </EmptyState>
          ) : (
            <>
              <ChartCard
                title="Helpful answers over time"
                subtitle="Share of ratings that were thumbs up, per day"
                table={
                  <div className="table-wrap">
                    <table className="table">
                      <thead>
                        <tr>
                          <th>Day</th>
                          <th className="num">Up</th>
                          <th className="num">Down</th>
                          <th className="num">Helpful</th>
                        </tr>
                      </thead>
                      <tbody>
                        {data.daily.map((d) => (
                          <tr key={d.date}>
                            <td>{d.date}</td>
                            <td className="num">{d.up}</td>
                            <td className="num">{d.down}</td>
                            <td className="num">{fmtPct(d.up_rate)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                }
              >
                <LineChart
                  days={days}
                  value={(d) => byDay.get(d)?.up_rate ?? null}
                  format={(n) => fmtPct(n)}
                  max={1}
                  label="Helpful"
                  detail={(d) => {
                    const r = byDay.get(d);
                    return r ? `${r.up} up · ${r.down} down` : null;
                  }}
                />
              </ChartCard>

              <div className="dash-grid">
                <ChartCard title="Why answers were rated down">
                  <BarList
                    rows={data.reasons.map((r) => ({ key: r.reason, label: REASON_LABEL[r.reason] ?? r.reason }))}
                    value={(k) => data.reasons.find((r) => r.reason === k)!.count}
                    format={fmtInt}
                    color="var(--series-2)"
                  />
                </ChartCard>
                <ChartCard title="Recent thumbs down" subtitle="Chat text shows only for your own chats">
                  {data.recent_negative.length === 0 ? (
                    <p className="hint">None in this range.</p>
                  ) : (
                    <ul className="list">
                      {data.recent_negative.slice(0, 8).map((n) => {
                        const Icon = n.target_type === "chat_message" ? MessageSquare : Bug;
                        const to =
                          n.target_type === "chat_message" && n.conversation_id
                            ? `/projects/${n.project_id}/chat/${n.conversation_id}`
                            : n.target_type === "debug_run"
                              ? `/projects/${n.project_id}/history`
                              : null;
                        return (
                          <li key={n.id} className="list-item" style={{ alignItems: "flex-start" }}>
                            <Icon size={16} className="muted" style={{ marginTop: 2 }} />
                            <div className="grow stack" style={{ gap: "0.25rem" }}>
                              <div className="row">
                                <span className="badge warn">{REASON_LABEL[n.reason ?? "unspecified"]}</span>
                                <span className="hint">
                                  {n.project} · {n.user} · {new Date(n.created_at).toLocaleDateString()}
                                </span>
                              </div>
                              {n.excerpt && (
                                <span className="small">
                                  <Redacted text={n.excerpt} />
                                </span>
                              )}
                              {n.comment && (
                                <span className="small muted">
                                  “<Redacted text={n.comment} />”
                                </span>
                              )}
                              {to && (
                                <Link to={to} className="small">
                                  Open {n.target_type === "chat_message" ? "conversation" : "debug history"}
                                </Link>
                              )}
                            </div>
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </ChartCard>
              </div>
            </>
          )}

          <EvalSection projects={data.projects} />
        </div>
      )}
    </>
  );
}
