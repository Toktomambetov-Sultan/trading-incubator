"use client";

import { useSearchParams, useRouter } from "next/navigation";
import { Suspense } from "react";

import { LineChart } from "@/components/charts";
import { Loading, Num } from "@/components/ui";
import { type WalkForward, useApi } from "@/lib/api";
import { fmtParams, fmtTs } from "@/lib/format";

const fmtEq = (v: number) => v.toLocaleString("en-US", { maximumFractionDigits: 0 });

function Detail({ id }: { id: string }) {
  const state = useApi<WalkForward>(`/api/walkforwards/${id}`);
  return (
    <Loading state={state}>
      {(w) => {
        const ratio = w.is_sharpe && w.is_sharpe > 0 && w.oos_sharpe !== null ? w.oos_sharpe / w.is_sharpe : null;
        return (
          <div className="stack">
            <h2>
              #{w.id} {w.strategy} v{w.version} · {w.symbol} {w.timeframe} · {fmtTs(w.start_ts, false)} → {fmtTs(w.end_ts, false)}
            </h2>
            <div className="tiles">
              <div className="tile">
                <div className="tile-label">In-sample Sharpe</div>
                <div className="tile-value">{w.is_sharpe?.toFixed(2) ?? "–"}</div>
              </div>
              <div className="tile">
                <div className="tile-label">Out-of-sample Sharpe</div>
                <div className="tile-value">{w.oos_sharpe?.toFixed(2) ?? "–"}</div>
              </div>
              <div className="tile">
                <div className="tile-label">OOS / IS</div>
                <div className="tile-value">{ratio === null ? "–" : ratio.toFixed(2)}</div>
              </div>
              <div className="tile">
                <div className="tile-label">OOS return</div>
                <div className={`tile-value ${w.oos_return && w.oos_return > 0 ? "pos" : "neg"}`}>
                  {w.oos_return === null ? "–" : `${(w.oos_return * 100).toFixed(1)}%`}
                </div>
              </div>
            </div>
            {w.config.oos_equity_ts && w.config.oos_equity_ts.length > 0 && (
              <LineChart ts={w.config.oos_equity_ts} values={w.config.oos_equity ?? []} kind="area" color="blue" format={fmtEq} label="Stitched out-of-sample equity (USDT)" />
            )}
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Fold</th>
                    <th>Train</th>
                    <th>Test (unseen)</th>
                    <th className="num">IS Sharpe</th>
                    <th className="num">OOS Sharpe</th>
                    <th className="num">OOS return</th>
                    <th className="num">OOS trades</th>
                    <th>Chosen parameters</th>
                  </tr>
                </thead>
                <tbody>
                  {w.folds.map((f) => (
                    <tr key={f.index}>
                      <td>{f.index + 1}</td>
                      <td className="muted">
                        {fmtTs(f.train_ts[0], false)} → {fmtTs(f.train_ts[1], false)}
                      </td>
                      <td className="muted">
                        {fmtTs(f.test_ts[0], false)} → {fmtTs(f.test_ts[1], false)}
                      </td>
                      <Num name="sharpe" v={f.is_metrics.sharpe} />
                      <Num name="sharpe" v={f.oos_metrics.sharpe} />
                      <Num name="total_return" v={f.oos_metrics.total_return} />
                      <td className="num">{f.oos_metrics.trades ?? "–"}</td>
                      <td className="mono">{f.best_params ? fmtParams(f.best_params) : "no usable set"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        );
      }}
    </Loading>
  );
}

function WalkForwardPage() {
  const id = useSearchParams().get("id");
  const router = useRouter();
  const list = useApi<WalkForward[]>("/api/walkforwards");
  return (
    <div className="stack">
      <div className="page-head">
        <h1>Walk-forward</h1>
        <span className="muted">Parameters are chosen on each train window and scored on the next, unseen, test window.</span>
      </div>
      <Loading state={list}>
        {(ws) =>
          !ws.length ? (
            <div className="card">
              None yet. Run <span className="mono">incubator walkforward ma_cross</span>.
            </div>
          ) : (
            <div className="row">
              <label>
                Run
                <select value={id ?? String(ws[0].id)} onChange={(e) => router.push(`/walkforward/?id=${e.target.value}`)}>
                  {ws.map((w) => (
                    <option key={w.id} value={w.id}>
                      #{w.id} {w.strategy} {w.symbol} {w.timeframe} · {fmtTs(w.created_ts)}
                    </option>
                  ))}
                </select>
              </label>
            </div>
          )
        }
      </Loading>
      {(id || list.data?.length) && <Detail id={id ?? String(list.data?.[0]?.id)} />}
    </div>
  );
}

export default function Page() {
  return (
    <Suspense fallback={<div className="muted">Loading…</div>}>
      <WalkForwardPage />
    </Suspense>
  );
}
