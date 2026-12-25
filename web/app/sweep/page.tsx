"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useState } from "react";

import { Heatmap } from "@/components/heatmap";
import { Glossary, Loading, Num, Th } from "@/components/ui";
import { type SweepDetail, useApi } from "@/lib/api";
import { METRIC_LABELS, fmtParams, fmtTs } from "@/lib/format";

const METRICS = ["sharpe", "total_return", "cagr", "max_drawdown", "sortino", "calmar", "profit_factor", "win_rate", "trades"];

function SweepPage() {
  const id = useSearchParams().get("id");
  const state = useApi<SweepDetail>(id ? `/api/sweeps/${id}` : null);
  const [x, setX] = useState("");
  const [y, setY] = useState("");
  const [metric, setMetric] = useState("sharpe");
  const [minTrades, setMinTrades] = useState(10);

  const s = state.data;
  const numeric = useMemo(
    () => (s ? s.varying.filter((k) => s.points.some((p) => typeof p.params[k] === "number")) : []),
    [s],
  );
  useEffect(() => {
    if (numeric.length && !x) {
      setX(numeric[0]);
      setY(numeric[1] ?? numeric[0]);
    }
  }, [numeric, x]);

  const top = useMemo(() => {
    if (!s) return [];
    const lower = metric === "max_drawdown";
    return s.points
      .filter((p) => !p.error && (p.metrics.trades ?? 0) >= minTrades && p.metrics[metric] != null)
      .sort((a, b) => ((lower ? -1 : 1) * ((b.metrics[metric] as number) - (a.metrics[metric] as number))))
      .slice(0, 15);
  }, [s, metric, minTrades]);

  if (!id) return <div className="error">No sweep id in the address (?id=…).</div>;
  return (
    <Loading state={state}>
      {(s) => (
        <div className="stack">
          <div className="page-head">
            <h1>
              Sweep #{s.id} · {s.strategy} v{s.version}
            </h1>
            <span className="muted">
              {s.symbol} {s.timeframe} · {fmtTs(s.start_ts, false)} → {fmtTs(s.end_ts, false)} · {s.method} · {s.n_points} sets ·{" "}
              {s.points.filter((p) => p.error).length} errors · {s.seconds.toFixed(1)} s
            </span>
          </div>
          <div className="row">
            <label>
              x
              <select value={x} onChange={(e) => setX(e.target.value)}>
                {numeric.map((k) => (
                  <option key={k}>{k}</option>
                ))}
              </select>
            </label>
            <label>
              y
              <select value={y} onChange={(e) => setY(e.target.value)}>
                {numeric.map((k) => (
                  <option key={k}>{k}</option>
                ))}
              </select>
            </label>
            <label>
              Metric
              <select value={metric} onChange={(e) => setMetric(e.target.value)}>
                {METRICS.map((m) => (
                  <option key={m} value={m}>
                    {METRIC_LABELS[m] ?? m}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Min trades
              <input type="number" min={0} value={minTrades} onChange={(e) => setMinTrades(Number(e.target.value) || 0)} style={{ width: 80 }} />
            </label>
          </div>
          {numeric.length < 2 ? (
            <p className="muted">A heatmap needs at least two numeric parameters that vary in this sweep.</p>
          ) : (
            x && y && <div className="card"><Heatmap points={s.points} xKey={x} yKey={y} metric={metric} minTrades={minTrades} /></div>
          )}
          <section>
            <h2>Best parameter sets by {METRIC_LABELS[metric] ?? metric}</h2>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>#</th>
                    <Th num label="Sharpe" />
                    <Th num label="Return" />
                    <Th num label="Max DD" />
                    <Th num label="PF" />
                    <Th num label="Trades" />
                    <th>Parameters</th>
                  </tr>
                </thead>
                <tbody>
                  {top.map((p, i) => (
                    <tr key={i}>
                      <td>{i + 1}</td>
                      <Num name="sharpe" v={p.metrics.sharpe} />
                      <Num name="total_return" v={p.metrics.total_return} />
                      <Num name="max_drawdown" v={p.metrics.max_drawdown} />
                      <Num name="profit_factor" v={p.metrics.profit_factor} />
                      <td className="num">{p.metrics.trades}</td>
                      <td className="mono">{fmtParams(p.params)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Glossary terms={["Sharpe", "Return", "Max DD", "PF", "Trades"]} />
            <p className="muted">
              Backtest a set with <span className="mono">incubator backtest {s.strategy} -p name=value …</span>, then promote it.
            </p>
          </section>
        </div>
      )}
    </Loading>
  );
}

export default function Page() {
  return (
    <Suspense fallback={<div className="muted">Loading…</div>}>
      <SweepPage />
    </Suspense>
  );
}
