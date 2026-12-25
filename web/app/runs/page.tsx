"use client";

import { useMemo, useState } from "react";

import { Glossary, Loading, Num, RunLink, StageBadge, Th, VersionLink } from "@/components/ui";
import { type Run, useApi } from "@/lib/api";
import { fmtTs } from "@/lib/format";

export default function RunsPage() {
  const runs = useApi<Run[]>("/api/runs?limit=5000");
  const [q, setQ] = useState("");
  const [kind, setKind] = useState("");
  const filtered = useMemo(() => {
    const s = q.trim().toLowerCase();
    return (runs.data ?? []).filter(
      (r) => (!kind || r.kind === kind) && (!s || `${r.id} ${r.strategy} ${r.symbol} ${r.purpose}`.toLowerCase().includes(s)),
    );
  }, [runs.data, q, kind]);

  return (
    <>
      <div className="page-head">
        <h1>Runs</h1>
        <span className="muted">Every stored backtest and paper run. Open one to inspect its trades and curves.</span>
      </div>
      <div className="row" style={{ marginBottom: 12 }}>
        <input placeholder="Filter: strategy, symbol, purpose, id" value={q} onChange={(e) => setQ(e.target.value)} style={{ minWidth: 280 }} />
        <label>
          Kind
          <select value={kind} onChange={(e) => setKind(e.target.value)}>
            <option value="">all</option>
            <option value="backtest">backtest</option>
            <option value="paper">paper</option>
          </select>
        </label>
        <span className="muted">{filtered.length} runs</span>
      </div>
      <Loading state={runs}>
        {() => (
          <>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Run</th>
                  <th>Created</th>
                  <th>Candidate</th>
                  <th>Kind</th>
                  <th>Purpose</th>
                  <th>Market</th>
                  <th>Period</th>
                  <Th num label="Return" />
                  <Th num label="Max DD" />
                  <Th num label="Sharpe" />
                  <Th num label="Trades" />
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((r) => (
                  <tr key={r.id}>
                    <td>
                      <RunLink id={r.id} />
                    </td>
                    <td className="muted">{fmtTs(r.created_ts)}</td>
                    <td>
                      <VersionLink id={r.version_id}>
                        #{r.version_id} {r.strategy}
                      </VersionLink>{" "}
                      {r.stage && <StageBadge stage={r.stage} />}
                    </td>
                    <td>{r.kind}</td>
                    <td>{r.purpose}</td>
                    <td>
                      {r.symbol} {r.timeframe}
                    </td>
                    <td className="muted">
                      {fmtTs(r.start_ts, false)} → {fmtTs(r.end_ts, false)}
                    </td>
                    <Num name="total_return" v={r.metrics.total_return} />
                    <Num name="max_drawdown" v={r.metrics.max_drawdown} />
                    <Num name="sharpe" v={r.metrics.sharpe} />
                    <td className="num">{r.n_trades}</td>
                    <td>{r.status}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <Glossary terms={["Return", "Max DD", "Sharpe", "Trades"]} />
          </>
        )}
      </Loading>
    </>
  );
}
