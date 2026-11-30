import type { LucideIcon } from "lucide-react";
import { BarChart3, Table2 } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";

// ---------- formatting ----------

export const fmtInt = (n: number) => n.toLocaleString();
export const fmtCompact = (n: number) =>
  Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 }).format(n);
export const fmtMoney = (n: number) =>
  n === 0 ? "$0" : n < 0.01 ? `$${n.toFixed(4)}` : Intl.NumberFormat(undefined, { style: "currency", currency: "USD" }).format(n);
export const fmtMs = (ms: number | null) => (ms == null ? "—" : ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${ms}ms`);
export const fmtPct = (r: number | null) => (r == null ? "—" : `${Math.round(r * 100)}%`);
export const fmtDay = (iso: string) =>
  new Date(`${iso}T00:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" });

/** Every date from start to end inclusive, as YYYY-MM-DD, so gaps show as zero rather than vanish. */
export function daysBetween(start: string, end: string): string[] {
  const out: string[] = [];
  const d = new Date(`${start}T00:00:00`);
  const last = new Date(`${end}T00:00:00`);
  while (d <= last) {
    out.push(`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`);
    d.setDate(d.getDate() + 1);
  }
  return out;
}

/** Evenly stepped axis ticks (1, 2, 2.5 or 5 × 10ⁿ), so labels land on round numbers. */
function niceTicks(v: number, count = 4, integer = false): number[] {
  if (v <= 0) return integer ? [0, 1] : [0, 0.25, 0.5, 0.75, 1];
  const raw = v / count;
  const exp = 10 ** Math.floor(Math.log10(raw));
  const f = raw / exp;
  let step = (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * exp;
  // Counts step in whole numbers: "0.25 questions" is not a thing.
  if (integer) step = Math.max(1, Math.ceil(step));
  const steps = Math.ceil(v / step);
  return Array.from({ length: steps + 1 }, (_, i) => i * step);
}

function useWidth<T extends HTMLElement>(): [React.RefObject<T>, number] {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(640);
  useEffect(() => {
    if (!ref.current) return;
    const ro = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);
  return [ref, width];
}

// ---------- card with chart/table toggle ----------

export function ChartCard({
  title,
  subtitle,
  actions,
  table,
  children,
}: {
  title: string;
  subtitle?: ReactNode;
  actions?: ReactNode;
  table?: ReactNode;
  children: ReactNode;
}) {
  const [view, setView] = useState<"chart" | "table">("chart");
  return (
    <section className="card chart-card">
      <div className="card-header">
        <div>
          <h2>{title}</h2>
          {subtitle && <p className="hint">{subtitle}</p>}
        </div>
        <div className="row">
          {actions}
          {table && (
            <div className="segmented" role="group" aria-label="View">
              <button className={view === "chart" ? "on" : ""} onClick={() => setView("chart")} aria-pressed={view === "chart"}>
                <BarChart3 size={14} /> Chart
              </button>
              <button className={view === "table" ? "on" : ""} onClick={() => setView("table")} aria-pressed={view === "table"}>
                <Table2 size={14} /> Table
              </button>
            </div>
          )}
        </div>
      </div>
      {view === "chart" || !table ? children : table}
    </section>
  );
}

export function Legend({ items }: { items: { key: string; label: string; color: string }[] }) {
  return (
    <div className="legend">
      {items.map((i) => (
        <span key={i.key}>
          <i style={{ background: i.color }} />
          {i.label}
        </span>
      ))}
    </div>
  );
}

// ---------- stacked bars ----------

export interface Series {
  key: string;
  label: string;
  color: string;
}

const PAD = { top: 12, right: 8, bottom: 26, left: 52 };
const HEIGHT = 240;

export function StackedBarChart({
  days,
  series,
  values,
  format,
  selected,
  onSelect,
  integer = false,
}: {
  days: string[];
  series: Series[];
  values: (day: string, key: string) => number;
  format: (n: number) => string;
  selected?: string | null;
  onSelect?: (day: string | null) => void;
  integer?: boolean;
}) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const totals = days.map((d) => series.reduce((sum, s) => sum + values(d, s.key), 0));
  const ticks = niceTicks(Math.max(0, ...totals), 4, integer);
  const max = ticks[ticks.length - 1];
  const plotW = Math.max(10, width - PAD.left - PAD.right);
  const plotH = HEIGHT - PAD.top - PAD.bottom;
  const step = plotW / Math.max(1, days.length);
  const barW = Math.max(2, Math.min(28, step * 0.7));
  const y = (v: number) => PAD.top + plotH - (v / max) * plotH;
  const labelEvery = Math.ceil(days.length / Math.max(1, Math.floor(plotW / 64)));
  const active = hover ?? (selected ? days.indexOf(selected) : -1);

  return (
    <div className="chart" ref={ref}>
      <svg width={width} height={HEIGHT} role="img" aria-label="Daily totals by series">
        {ticks.map((t) => (
          <g key={t}>
            <line className="grid" x1={PAD.left} x2={PAD.left + plotW} y1={y(t)} y2={y(t)} />
            <text className="axis" x={PAD.left - 8} y={y(t)} dy="0.32em" textAnchor="end">
              {format(t)}
            </text>
          </g>
        ))}
        {days.map((d, i) =>
          i % labelEvery === 0 ? (
            <text key={d} className="axis" x={PAD.left + step * i + step / 2} y={HEIGHT - 8} textAnchor="middle">
              {fmtDay(d)}
            </text>
          ) : null,
        )}
        {days.map((d, i) => {
          const x = PAD.left + step * i + (step - barW) / 2;
          let acc = 0;
          const segs = series
            .map((s) => ({ s, v: values(d, s.key) }))
            .filter((seg) => seg.v > 0);
          const dim = active >= 0 && active !== i;
          return (
            <g
              key={d}
              className={`bar-group${dim ? " dim" : ""}${selected === d ? " selected" : ""}`}
              tabIndex={0}
              role="button"
              aria-label={`${fmtDay(d)}: ${format(totals[i])}`}
              onPointerEnter={() => setHover(i)}
              onPointerLeave={() => setHover(null)}
              onFocus={() => setHover(i)}
              onBlur={() => setHover(null)}
              onClick={() => onSelect?.(selected === d ? null : d)}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  onSelect?.(selected === d ? null : d);
                }
              }}
            >
              {/* The hit target is the whole column, not just the painted bar. */}
              <rect className="hit" x={PAD.left + step * i} y={PAD.top} width={step} height={plotH} />
              {segs.map(({ s, v }, j) => {
                const top = y(acc + v);
                const h = y(acc) - top;
                acc += v;
                const isTop = j === segs.length - 1;
                // 2px surface gap between stacked segments.
                const gap = j > 0 ? 2 : 0;
                return (
                  <path
                    key={s.key}
                    fill={s.color}
                    d={roundedTop(x, top, barW, Math.max(0, h - gap), isTop ? Math.min(4, barW / 2) : 0)}
                  />
                );
              })}
            </g>
          );
        })}
        <line className="baseline" x1={PAD.left} x2={PAD.left + plotW} y1={y(0)} y2={y(0)} />
      </svg>
      {hover !== null && (
        <div
          className="tooltip"
          style={{ left: Math.min(width - 190, Math.max(0, PAD.left + step * hover + step / 2 - 90)) }}
        >
          <strong>{fmtDay(days[hover])}</strong>
          {series.map((s) => (
            <div key={s.key} className="tip-row">
              <i style={{ background: s.color }} />
              <b>{format(values(days[hover], s.key))}</b>
              <span>{s.label}</span>
            </div>
          ))}
          <div className="tip-row total">
            <b>{format(totals[hover])}</b>
            <span>Total{onSelect ? " · click for details" : ""}</span>
          </div>
        </div>
      )}
    </div>
  );
}

function roundedTop(x: number, y: number, w: number, h: number, r: number): string {
  if (h <= 0) return "";
  const rr = Math.min(r, h);
  return `M${x},${y + h} V${y + rr} Q${x},${y} ${x + rr},${y} H${x + w - rr} Q${x + w},${y} ${x + w},${y + rr} V${y + h} Z`;
}

// ---------- single-series line ----------

export function LineChart({
  days,
  value,
  format,
  max,
  label,
  detail,
}: {
  days: string[];
  value: (day: string) => number | null;
  format: (n: number) => string;
  max?: number;
  label: string;
  detail?: (day: string) => string | null;
}) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const vals = days.map(value);
  const ticks = max ? [0, 0.25, 0.5, 0.75, 1].map((f) => f * max) : niceTicks(Math.max(0, ...vals.map((v) => v ?? 0)));
  const top = ticks[ticks.length - 1];
  const plotW = Math.max(10, width - PAD.left - PAD.right);
  const plotH = HEIGHT - PAD.top - PAD.bottom;
  const step = days.length > 1 ? plotW / (days.length - 1) : plotW;
  const x = (i: number) => PAD.left + (days.length > 1 ? step * i : plotW / 2);
  const y = (v: number) => PAD.top + plotH - (v / top) * plotH;
  const labelEvery = Math.ceil(days.length / Math.max(1, Math.floor(plotW / 64)));

  // Break the line where there's no data instead of drawing through the gap.
  const segments: string[] = [];
  let current = "";
  vals.forEach((v, i) => {
    if (v == null) {
      if (current) segments.push(current);
      current = "";
    } else current += `${current ? "L" : "M"}${x(i)},${y(v)} `;
  });
  if (current) segments.push(current);

  const nearest = (clientX: number, rect: DOMRect) =>
    Math.max(0, Math.min(days.length - 1, Math.round((clientX - rect.left - PAD.left) / (step || 1))));

  return (
    <div className="chart" ref={ref}>
      <svg
        width={width}
        height={HEIGHT}
        role="img"
        aria-label={label}
        onPointerMove={(e) => setHover(nearest(e.clientX, e.currentTarget.getBoundingClientRect()))}
        onPointerLeave={() => setHover(null)}
      >
        {ticks.map((t) => (
          <g key={t}>
            <line className="grid" x1={PAD.left} x2={PAD.left + plotW} y1={y(t)} y2={y(t)} />
            <text className="axis" x={PAD.left - 8} y={y(t)} dy="0.32em" textAnchor="end">
              {format(t)}
            </text>
          </g>
        ))}
        {days.map((d, i) =>
          i % labelEvery === 0 ? (
            <text key={d} className="axis" x={x(i)} y={HEIGHT - 8} textAnchor="middle">
              {fmtDay(d)}
            </text>
          ) : null,
        )}
        <line className="baseline" x1={PAD.left} x2={PAD.left + plotW} y1={y(0)} y2={y(0)} />
        {segments.map((d, i) => (
          <path key={i} d={d} className="line" />
        ))}
        {vals.map((v, i) => (v != null ? <circle key={i} className="dot" cx={x(i)} cy={y(v)} r={hover === i ? 5 : 3} /> : null))}
        {hover !== null && <line className="crosshair" x1={x(hover)} x2={x(hover)} y1={PAD.top} y2={PAD.top + plotH} />}
      </svg>
      {hover !== null && (
        <div className="tooltip" style={{ left: Math.min(width - 190, Math.max(0, x(hover) - 90)) }}>
          <strong>{fmtDay(days[hover])}</strong>
          <div className="tip-row">
            <i className="line-key" />
            <b>{vals[hover] == null ? "No data" : format(vals[hover]!)}</b>
            <span>{label}</span>
          </div>
          {detail?.(days[hover]) && <div className="tip-row muted">{detail(days[hover])}</div>}
        </div>
      )}
    </div>
  );
}

// ---------- horizontal bar list ----------

export function BarList({
  rows,
  value,
  format,
  label,
  onClick,
  active,
  color = "var(--series-1)",
  colorOf,
}: {
  rows: { key: string; label?: string }[];
  value: (key: string) => number;
  format: (n: number) => string;
  label?: (row: { key: string; label?: string }) => ReactNode;
  onClick?: (key: string) => void;
  active?: string;
  color?: string;
  // Rows that are series elsewhere on the page keep their series color.
  colorOf?: (key: string) => string | undefined;
}) {
  const max = Math.max(0, ...rows.map((r) => value(r.key))) || 1;
  if (!rows.length) return <p className="hint">No data in this range.</p>;
  return (
    <ul className="barlist">
      {rows.map((r) => {
        const v = value(r.key);
        const content = (
          <>
            <span className="barlist-label">{label ? label(r) : r.label ?? r.key}</span>
            <span className="barlist-track">
              <span style={{ width: `${(v / max) * 100}%`, background: colorOf?.(r.key) ?? color }} />
            </span>
            <span className="barlist-value">{format(v)}</span>
          </>
        );
        return (
          <li key={r.key} className={active === r.key ? "active" : ""}>
            {onClick ? (
              <button className="barlist-row" onClick={() => onClick(r.key)} aria-pressed={active === r.key}>
                {content}
              </button>
            ) : (
              <div className="barlist-row">{content}</div>
            )}
          </li>
        );
      })}
    </ul>
  );
}

// ---------- KPI tile ----------

export function Kpi({
  label,
  value,
  previous,
  current,
  higherIsBetter = null,
  hint,
  icon: Icon,
}: {
  label: string;
  value: string;
  /** A small icon chip beside the label. */
  icon?: LucideIcon;
  current?: number | null;
  previous?: number | null;
  // null: a change is neither good nor bad (e.g. more requests), so it isn't colored.
  higherIsBetter?: boolean | null;
  hint?: string;
}) {
  let delta: ReactNode = null;
  if (current != null && previous != null && previous !== 0) {
    const change = (current - previous) / Math.abs(previous);
    const good = change === 0 || higherIsBetter === null ? null : (change > 0) === higherIsBetter;
    delta = (
      <span className={`delta ${good === null ? "" : good ? "good" : "bad"}`}>
        {change > 0 ? "▲" : change < 0 ? "▼" : "■"} {Math.abs(Math.round(change * 100))}%
      </span>
    );
  } else if (current != null && previous === 0 && current > 0) {
    delta = <span className="delta">new</span>;
  }
  return (
    <div className="kpi">
      <span className="kpi-top">
        <span className="kpi-label">{label}</span>
        {Icon && <span className="kpi-icon" aria-hidden><Icon size={15} /></span>}
      </span>
      <span className="kpi-value">{value}</span>
      <span className="kpi-foot">
        {delta}
        {hint && <span className="hint">{hint}</span>}
      </span>
    </div>
  );
}
