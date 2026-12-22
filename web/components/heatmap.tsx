"use client";

import { useMemo, useState } from "react";

import type { SweepPoint } from "@/lib/api";
import { METRIC_LABELS, fmtMetric, fmtParams } from "@/lib/format";
import { divColor, seqColor, useTheme } from "@/lib/theme";

// Metrics with a meaningful zero get a diverging scale (red < 0 < blue).
const SIGNED = new Set(["total_return", "cagr", "sharpe", "sortino", "calmar", "avg_trade", "buy_hold_return"]);
const LOWER_BETTER = new Set(["max_drawdown"]);
const MAX_AXIS = 12;

type Axis = { labels: string[]; index: (v: number) => number };

function makeAxis(values: number[]): Axis {
  const uniq = [...new Set(values)].sort((a, b) => a - b);
  if (uniq.length <= MAX_AXIS) {
    return { labels: uniq.map((v) => String(+v.toFixed(4))), index: (v) => uniq.indexOf(v) };
  }
  // too many distinct values (random search): equal-width bins
  const lo = uniq[0];
  const hi = uniq[uniq.length - 1];
  const n = 10;
  const w = (hi - lo) / n;
  const fmt = (x: number) => String(+x.toFixed(Math.abs(w) < 1 ? 2 : 0));
  return {
    labels: Array.from({ length: n }, (_, i) => `${fmt(lo + i * w)}–${fmt(lo + (i + 1) * w)}`),
    index: (v) => Math.min(n - 1, Math.floor((v - lo) / w)),
  };
}

function luminance(hex: string): number {
  const n = parseInt(hex.slice(1), 16);
  const ch = [(n >> 16) & 255, (n >> 8) & 255, n & 255].map((c) => {
    const s = c / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2];
}

type Cell = { value: number; point: SweepPoint; count: number };

/** Best value of `metric` for each (x, y) parameter pair, over all other parameters. */
export function Heatmap({ points, xKey, yKey, metric, minTrades }: { points: SweepPoint[]; xKey: string; yKey: string; metric: string; minTrades: number }) {
  const theme = useTheme();
  const [hover, setHover] = useState<{ cell: Cell; x: string; y: string } | null>(null);

  const { xAxis, yAxis, cells, lo, hi } = useMemo(() => {
    const ok = points.filter(
      (p) => !p.error && typeof p.params[xKey] === "number" && typeof p.params[yKey] === "number" && (p.metrics.trades ?? 0) >= minTrades && p.metrics[metric] !== null && p.metrics[metric] !== undefined,
    );
    const xAxis = makeAxis(ok.map((p) => p.params[xKey] as number));
    const yAxis = makeAxis(ok.map((p) => p.params[yKey] as number));
    const cells = new Map<string, Cell>();
    const better = (a: number, b: number) => (LOWER_BETTER.has(metric) ? a < b : a > b);
    for (const p of ok) {
      const k = `${xAxis.index(p.params[xKey] as number)},${yAxis.index(p.params[yKey] as number)}`;
      const v = p.metrics[metric] as number;
      const c = cells.get(k);
      if (!c) cells.set(k, { value: v, point: p, count: 1 });
      else {
        c.count += 1;
        if (better(v, c.value)) {
          c.value = v;
          c.point = p;
        }
      }
    }
    const vals = [...cells.values()].map((c) => c.value);
    return { xAxis, yAxis, cells, lo: Math.min(...vals), hi: Math.max(...vals) };
  }, [points, xKey, yKey, metric, minTrades]);

  if (!cells.size) return <p className="muted">No parameter set with at least {minTrades} trades has both {xKey} and {yKey} as numbers.</p>;

  const color = (v: number) => {
    if (SIGNED.has(metric)) {
      const m = Math.max(Math.abs(lo), Math.abs(hi)) || 1;
      return divColor(theme, v / m);
    }
    const t = hi > lo ? (v - lo) / (hi - lo) : 1;
    return seqColor(theme, LOWER_BETTER.has(metric) ? 1 - t : t);
  };
  const showText = xAxis.labels.length <= 10 && yAxis.labels.length <= 14;

  return (
    <div className="heatmap">
      <div className="heatmap-grid" style={{ gridTemplateColumns: `auto repeat(${xAxis.labels.length}, minmax(44px, 1fr))` }}>
        {/* rows from high y to low y */}
        {[...yAxis.labels].reverse().map((yl, ri) => {
          const yi = yAxis.labels.length - 1 - ri;
          return [
            <div key={`y${yi}`} className="hm-ylabel">{yl}</div>,
            ...xAxis.labels.map((xl, xi) => {
              const c = cells.get(`${xi},${yi}`);
              if (!c) return <div key={`${xi},${yi}`} className="hm-cell hm-empty" aria-label="not tested" />;
              const bg = color(c.value);
              const fg = luminance(bg) > 0.35 ? "#191919" : "#ffffff";
              return (
                <div
                  key={`${xi},${yi}`}
                  className="hm-cell"
                  style={{ background: bg, color: fg }}
                  onMouseEnter={() => setHover({ cell: c, x: xl, y: yl })}
                  onMouseLeave={() => setHover(null)}
                  title={`${xKey} ${xl}, ${yKey} ${yl}: ${fmtMetric(metric, c.value)} (best of ${c.count})`}
                >
                  {showText ? fmtMetric(metric, c.value) : ""}
                </div>
              );
            }),
          ];
        })}
        <div />
        {xAxis.labels.map((xl) => (
          <div key={`x${xl}`} className="hm-xlabel">{xl}</div>
        ))}
      </div>
      <div className="hm-axes muted">
        x: <b>{xKey}</b> · y: <b>{yKey}</b> · cell: best {METRIC_LABELS[metric] ?? metric} over the other parameters
      </div>
      <div className="hm-legend">
        <span>{fmtMetric(metric, SIGNED.has(metric) ? -Math.max(Math.abs(lo), Math.abs(hi)) : lo)}</span>
        <span
          className="hm-ramp"
          style={{
            background: `linear-gradient(to right, ${Array.from({ length: 11 }, (_, i) =>
              SIGNED.has(metric) ? divColor(theme, i / 5 - 1) : seqColor(theme, LOWER_BETTER.has(metric) ? 1 - i / 10 : i / 10),
            ).join(",")})`,
          }}
        />
        <span>{fmtMetric(metric, SIGNED.has(metric) ? Math.max(Math.abs(lo), Math.abs(hi)) : hi)}</span>
      </div>
      <div className="hm-tooltip">
        {hover ? (
          <>
            <b>{fmtMetric(metric, hover.cell.value)}</b> {METRIC_LABELS[metric] ?? metric} at {xKey} {hover.x}, {yKey} {hover.y} · best of {hover.cell.count} · trades {fmtMetric("trades", hover.cell.point.metrics.trades)} · <span className="mono">{fmtParams(hover.cell.point.params)}</span>
          </>
        ) : (
          <span className="muted">Hover a cell for its best parameter set.</span>
        )}
      </div>
    </div>
  );
}
