import { AlertTriangle, Coins, Download, Pencil, Timer, Wallet, X, Zap } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { api, type Budget, type UsageInsights, type UsageRequest } from "../api";
import { FilterBar, useInsightFilters } from "../pages/InsightsPage";
import BudgetModal from "./BudgetModal";
import {
  BarList,
  ChartCard,
  Kpi,
  Legend,
  StackedBarChart,
  daysBetween,
  fmtCompact,
  fmtDay,
  fmtInt,
  fmtMoney,
  fmtMs,
  fmtPct,
  type Series,
} from "./charts";
import { Alert } from "./ui";

// Fixed order: a feature keeps its color whatever the filter.
export const FEATURES: Series[] = [
  { key: "chat", label: "Chat", color: "var(--series-1)" },
  { key: "debug_analysis", label: "Debug analysis", color: "var(--series-2)" },
  { key: "claim_check", label: "Claim checks", color: "var(--series-3)" },
  { key: "embedding", label: "Embeddings", color: "var(--series-4)" },
  { key: "eval", label: "Evaluations", color: "var(--series-5)" },
  { key: "timeline", label: "Incident timelines", color: "var(--series-6)" },
  { key: "digest", label: "Digests", color: "var(--series-7)" },
];
const featureLabel = (k: string) => FEATURES.find((f) => f.key === k)?.label ?? k;

type Metric = "tokens" | "cost" | "requests";
const METRICS: { key: Metric; label: string; format: (n: number) => string }[] = [
  { key: "tokens", label: "Tokens", format: fmtCompact },
  { key: "cost", label: "Cost", format: fmtMoney },
  { key: "requests", label: "Requests", format: fmtCompact },
];

function BudgetRow({ b, onEdit }: { b: Budget; onEdit: () => void }) {
  const bars: { label: string; used: number; limit: number; format: (n: number) => string }[] = [];
  if (b.budget_usd) bars.push({ label: "Cost", used: b.month_cost, limit: b.budget_usd, format: fmtMoney });
  if (b.token_budget) bars.push({ label: "Tokens", used: b.month_tokens, limit: b.token_budget, format: fmtCompact });
  return (
    <li className="list-item wrap" style={{ alignItems: "flex-start" }}>
      <div className="grow stack" style={{ gap: "0.45rem" }}>
        <div className="row spread">
          <strong>{b.name}</strong>
          <span className="muted small">
            This month: {fmtMoney(b.month_cost)} · {fmtCompact(b.month_tokens)} tokens
          </span>
        </div>
        {bars.length === 0 ? (
          <span className="hint">No budget set.</span>
        ) : (
          bars.map((bar) => {
            const share = bar.used / bar.limit;
            return (
              <div key={bar.label} className="stack" style={{ gap: "0.25rem" }}>
                <div className={`progress ${share >= 1 ? "over" : share >= 0.8 ? "warn" : ""}`}>
                  <span style={{ width: `${Math.min(100, share * 100)}%` }} />
                </div>
                <span className="hint">
                  {bar.label}: {bar.format(bar.used)} of {bar.format(bar.limit)} ({fmtPct(share)})
                  {share >= 1 ? " · over budget" : share >= 0.8 ? " · nearing budget" : ""}
                </span>
              </div>
            );
          })
        )}
      </div>
      {b.admin && (
        <button className="ghost sm" onClick={onEdit}>
          <Pencil size={14} /> Budget & prices
        </button>
      )}
    </li>
  );
}

export default function UsageDashboard() {
  const { filters, set } = useInsightFilters();
  const [data, setData] = useState<UsageInsights | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [metric, setMetric] = useState<Metric>("tokens");
  const [day, setDay] = useState<string | null>(null);
  const [requests, setRequests] = useState<UsageRequest[] | null>(null);
  const [editing, setEditing] = useState<Budget | null>(null);
  const [reload, setReload] = useState(0);
  const key = JSON.stringify(filters);

  useEffect(() => {
    setLoading(true);
    setError(null);
    api
      .usage(filters)
      .then(setData, (e) => setError(e.message))
      .finally(() => setLoading(false));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, reload]);

  useEffect(() => {
    setRequests(null);
    api.usageRequests(filters, day ?? undefined).then(setRequests, () => setRequests([]));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, day, reload]);

  const days = useMemo(() => (data ? daysBetween(data.range.start, data.range.end) : []), [data]);
  const daily = useMemo(() => {
    const m = new Map<string, number>();
    for (const r of data?.daily ?? []) m.set(`${r.date}|${r.feature}`, r[metric]);
    return m;
  }, [data, metric]);
  const visible = FEATURES.filter((f) => !filters.feature || f.key === filters.feature);
  const fmt = METRICS.find((m) => m.key === metric)!.format;

  const exportCsv = async () => {
    const blob = await api.usageCsv(filters);
    const url = URL.createObjectURL(blob);
    const a = Object.assign(document.createElement("a"), { href: url, download: `devlens-usage-${filters.start}-${filters.end}.csv` });
    a.click();
    URL.revokeObjectURL(url);
  };

  const t = data?.totals;
  const p = data?.previous;
  const anyAdmin = data?.projects.some((x) => x.admin);

  return (
    <>
      <FilterBar
        actions={
          <button className="secondary sm" onClick={exportCsv} disabled={!data}>
            <Download size={14} /> Export CSV
          </button>
        }
      >
        <select aria-label="Feature" value={filters.feature ?? ""} onChange={(e) => set({ feature: e.target.value || null })}>
          <option value="">All features</option>
          {FEATURES.map((f) => (
            <option key={f.key} value={f.key}>
              {f.label}
            </option>
          ))}
        </select>
        <select aria-label="Model" value={filters.model ?? ""} onChange={(e) => set({ model: e.target.value || null })}>
          <option value="">All models</option>
          {data?.options.models.map((m) => (
            <option key={m}>{m}</option>
          ))}
        </select>
        {data && data.options.users.length > 1 && (
          <select aria-label="Person" value={filters.user_id ?? ""} onChange={(e) => set({ user: e.target.value || null })}>
            <option value="">Everyone</option>
            {data.options.users.map((u) => (
              <option key={u.id} value={u.id}>
                {u.label}
              </option>
            ))}
          </select>
        )}
      </FilterBar>

      {error && <Alert kind="error">{error}</Alert>}
      {!data ? (
        !error && <p className="muted">Loading…</p>
      ) : (
        <div className={loading ? "refetching" : undefined}>
          <div className="kpis">
            <Kpi icon={Zap} label="Requests" value={fmtInt(t!.requests)} current={t!.requests} previous={p!.requests} hint="vs previous period" />
            <Kpi
              icon={Coins}
              label="Tokens"
              value={fmtCompact(t!.tokens)}
              current={t!.tokens}
              previous={p!.tokens}
              hint={`${fmtCompact(t!.prompt_tokens)} in · ${fmtCompact(t!.completion_tokens)} out`}
            />
            <Kpi icon={Wallet} label="Cost" value={fmtMoney(t!.cost)} current={t!.cost} previous={p!.cost} higherIsBetter={false} hint="at current prices" />
            <Kpi
              icon={Timer}
              label="Response time"
              value={fmtMs(t!.avg_latency_ms)}
              current={t!.avg_latency_ms}
              previous={p!.avg_latency_ms}
              higherIsBetter={false}
              hint={`p95 ${fmtMs(t!.p95_latency_ms)}`}
            />
            <Kpi
              icon={AlertTriangle}
              label="Failed calls"
              value={fmtPct(t!.error_rate)}
              current={t!.error_rate}
              previous={p!.error_rate}
              higherIsBetter={false}
              hint="errors and timeouts"
            />
          </div>

          <ChartCard
            title={`Daily ${METRICS.find((m) => m.key === metric)!.label.toLowerCase()} by feature`}
            subtitle={day ? `Showing calls on ${fmtDay(day)}` : "Click a day to see its calls"}
            actions={
              <div className="segmented" role="group" aria-label="Metric">
                {METRICS.map((m) => (
                  <button key={m.key} className={metric === m.key ? "on" : ""} aria-pressed={metric === m.key} onClick={() => setMetric(m.key)}>
                    {m.label}
                  </button>
                ))}
              </div>
            }
            table={
              <div className="table-wrap">
                <table className="table">
                  <thead>
                    <tr>
                      <th>Day</th>
                      {visible.map((f) => (
                        <th key={f.key} className="num">
                          {f.label}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {days.map((d) => (
                      <tr key={d}>
                        <td>{fmtDay(d)}</td>
                        {visible.map((f) => (
                          <td key={f.key} className="num">
                            {fmt(daily.get(`${d}|${f.key}`) ?? 0)}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            }
          >
            <Legend items={visible} />
            <StackedBarChart
              days={days}
              series={visible}
              values={(d, k) => daily.get(`${d}|${k}`) ?? 0}
              format={fmt}
              selected={day}
              onSelect={setDay}
            />
          </ChartCard>

          <div className="dash-grid">
            <ChartCard title="By feature" subtitle="Click to filter">
              <BarList
                rows={data.by_feature.map((r) => ({ key: r.key, label: featureLabel(r.key) }))}
                value={(k) => data.by_feature.find((r) => r.key === k)![metric]}
                format={fmt}
                active={filters.feature}
                colorOf={(k) => FEATURES.find((f) => f.key === k)?.color}
                onClick={(k) => set({ feature: filters.feature === k ? null : k })}
                label={(r) => (
                  <span className="row" style={{ gap: "0.4rem" }}>
                    <i className="swatch" style={{ background: FEATURES.find((f) => f.key === r.key)?.color }} />
                    {r.label}
                  </span>
                )}
              />
            </ChartCard>
            <ChartCard title="By model" subtitle="Click to filter">
              <BarList
                rows={data.by_model.map((r) => ({ key: r.key }))}
                value={(k) => data.by_model.find((r) => r.key === k)![metric]}
                format={fmt}
                active={filters.model}
                onClick={(k) => set({ model: filters.model === k ? null : k })}
              />
            </ChartCard>
            <ChartCard title="By project" subtitle="Click to focus on one project">
              <BarList
                rows={data.by_project.map((r) => ({ key: r.key, label: r.label }))}
                value={(k) => data.by_project.find((r) => r.key === k)![metric]}
                format={fmt}
                onClick={(k) => set({ projects: k })}
              />
            </ChartCard>
            <ChartCard
              title="By person"
              subtitle={anyAdmin ? "Names show for projects you administer" : "Only admins see other people's usage"}
            >
              <BarList
                rows={data.by_user.map((r) => ({ key: r.key, label: r.label }))}
                value={(k) => data.by_user.find((r) => r.key === k)![metric]}
                format={fmt}
                active={filters.user_id}
                onClick={
                  data.options.users.length > 1
                    ? (k) => k !== "__others__" && set({ user: filters.user_id === k ? null : k })
                    : undefined
                }
              />
            </ChartCard>
          </div>

          <section className="card stack" style={{ marginTop: "1rem" }}>
            <div className="card-header">
              <div>
                <h2>
                  <Wallet size={16} style={{ verticalAlign: "-2px" }} /> Monthly budgets
                </h2>
                <p className="hint">
                  Month to date. Admins get an email at 80% and 100%. Local models cost $0 until a price is set.
                </p>
              </div>
            </div>
            <ul className="list">
              {data.budgets.map((b) => (
                <BudgetRow key={b.project_id} b={b} onEdit={() => setEditing(b)} />
              ))}
            </ul>
          </section>

          <section className="card stack" style={{ marginTop: "1rem" }}>
            <div className="card-header">
              <div>
                <h2>{day ? `Calls on ${fmtDay(day)}` : "Recent calls"}</h2>
                <p className="hint">Metadata only: no prompts or answers are logged.</p>
              </div>
              {day && (
                <button className="ghost sm" onClick={() => setDay(null)}>
                  <X size={14} /> Clear day
                </button>
              )}
            </div>
            {requests === null ? (
              <p className="muted">Loading…</p>
            ) : requests.length === 0 ? (
              <p className="hint">No calls match these filters.</p>
            ) : (
              <div className="table-wrap">
                <table className="table">
                  <thead>
                    <tr>
                      <th>Time</th>
                      <th>Feature</th>
                      <th>Project</th>
                      <th>Person</th>
                      <th>Model</th>
                      <th className="num">Tokens in / out</th>
                      <th className="num">Time</th>
                      <th className="num">Cost</th>
                      <th>Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {requests.map((r, i) => (
                      <tr key={i}>
                        <td className="nowrap muted">{new Date(r.time).toLocaleString()}</td>
                        <td>{featureLabel(r.feature)}</td>
                        <td>{r.project}</td>
                        <td>{r.user}</td>
                        <td className="nowrap">{r.model}</td>
                        <td className="num">
                          {fmtInt(r.prompt_tokens)} / {fmtInt(r.completion_tokens)}
                          {r.estimated && <span title="Estimated from text length">*</span>}
                        </td>
                        <td className="num">{fmtMs(r.latency_ms)}</td>
                        <td className="num">{fmtMoney(r.cost)}</td>
                        <td>
                          <span className={`badge ${r.status === "ok" ? "ok" : "status-error"}`}>{r.status}</span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {requests?.some((r) => r.estimated) && <p className="hint">* Embedding tokens are estimated from text length.</p>}
          </section>
        </div>
      )}

      {editing && (
        <BudgetModal
          budget={editing}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            setReload((n) => n + 1);
          }}
        />
      )}
    </>
  );
}
