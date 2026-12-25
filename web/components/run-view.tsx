"use client";

import { useMemo, useState } from "react";

import { EquityPanel, PriceChart } from "@/components/charts";
import { Glossary, Loading, MetricTiles, Num, Th, VersionLink } from "@/components/ui";
import { type Candles, type Equity, type RunDetail, useApi } from "@/lib/api";
import { fmtMoney, fmtParams, fmtPrice, fmtTs } from "@/lib/format";

/** Everything about one stored run: metrics, price + trades, equity, drawdown, trade list. */
export function RunView({ runId, compact = false }: { runId: string; compact?: boolean }) {
  const run = useApi<RunDetail>(`/api/runs/${runId}`);
  const eq = useApi<Equity>(`/api/runs/${runId}/equity?max_points=4000`);
  const r = run.data;
  const candlePath = r
    ? `/api/candles?symbol=${r.symbol}&tf=${r.timeframe}&start=${r.start_ts}&end=${r.end_ts}&max_bars=3000`
    : null;
  const candles = useApi<Candles>(candlePath);
  const [showAll, setShowAll] = useState(false);

  const trades = useMemo(() => (r ? [...r.trades].reverse() : []), [r]);

  return (
    <Loading state={run}>
      {(r) => (
        <div className="stack">
          {!compact && (
            <div className="page-head">
              <h1>Run {r.id}</h1>
              <span className="muted">
                {r.kind} · {r.purpose} · {r.symbol} {r.timeframe} · {fmtTs(r.start_ts)} → {fmtTs(r.end_ts)} UTC
              </span>
              {r.version && (
                <VersionLink id={r.version.id}>
                  #{r.version.id} {r.version.strategy} v{r.version.version} ({r.version.stage})
                </VersionLink>
              )}
            </div>
          )}
          {!compact && r.version && <div className="card mono">{fmtParams(r.version.params)}</div>}
          <MetricTiles metrics={r.metrics} />
          {r.n_rejected > 0 && <p className="muted">{r.n_rejected} orders were rejected by the simulated exchange rules.</p>}

          <section>
            <h2>Price and trades</h2>
            <Loading state={candles}>
              {(c) => (
                <>
                  <PriceChart candles={c} trades={r.trades} />
                  <p className="muted">
                    ▲ long entry · ▼ short entry · ● exit (SL stop-loss, TP take-profit, exit = strategy order).
                    {c.merged > 1 && ` Each candle merges ${c.merged} ${c.timeframe} candles to keep the chart fast.`}
                  </p>
                </>
              )}
            </Loading>
          </section>

          <section>
            <h2>Equity and drawdown</h2>
            <Loading state={eq}>{(e) => <EquityPanel ts={e.ts} equity={e.equity} drawdown={e.drawdown} />}</Loading>
          </section>

          <section>
            <h2>
              Trades ({r.trades.length}){" "}
              {trades.length > 50 && (
                <button onClick={() => setShowAll((s) => !s)}>{showAll ? "show latest 50" : "show all"}</button>
              )}
            </h2>
            <div className="table-wrap" style={{ maxHeight: 520 }}>
              <table>
                <thead>
                  <tr>
                    <th>Side</th>
                    <th>Entry (UTC)</th>
                    <th>Exit (UTC)</th>
                    <th className="num">Qty</th>
                    <Th num label="Entry" />
                    <th className="num">Exit</th>
                    <Th num label="Gross" />
                    <Th num label="Fees" />
                    <Th num label="Funding" />
                    <Th num label="Net P&L" />
                    <Th label="Exit reason" />
                    <Th num label="Bars" />
                  </tr>
                </thead>
                <tbody>
                  {(showAll ? trades : trades.slice(0, 50)).map((t, i) => (
                    <tr key={i}>
                      <td>{t.side}</td>
                      <td>{fmtTs(t.entry_ts)}</td>
                      <td>{fmtTs(t.exit_ts)}</td>
                      <td className="num">{t.qty}</td>
                      <td className="num">{fmtPrice(t.entry_price)}</td>
                      <td className="num">{fmtPrice(t.exit_price)}</td>
                      <td className="num">{fmtMoney(t.gross_pnl)}</td>
                      <td className="num">{fmtMoney(t.fees)}</td>
                      <td className="num">{fmtMoney(t.funding)}</td>
                      <Num name="net_pnl" v={t.net_pnl} />
                      <td>{t.exit_reason.replace("_", " ")}</td>
                      <td className="num">{t.bars_held}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Glossary terms={["Gross", "Fees", "Funding", "Net P&L", "Bars", "Exit reason"]} />
          </section>
          {!compact && (
            <details>
              <summary className="muted">Backtest settings</summary>
              <pre className="mono card">{JSON.stringify(r.config, null, 2)}</pre>
            </details>
          )}
        </div>
      )}
    </Loading>
  );
}
