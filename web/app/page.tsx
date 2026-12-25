"use client";

import Link from "next/link";
import { useState } from "react";

import { Glossary, Loading, Num, RunLink, STAGES, StageBadge, Th, VersionLink } from "@/components/ui";
import { type Version, useApi } from "@/lib/api";
import { fmtParams } from "@/lib/format";

const ORDER = ["paper", "validation", "backtest", "live", "retired"];
const COLS = ["total_return", "cagr", "max_drawdown", "sharpe", "profit_factor", "win_rate", "trades"];

export default function Leaderboard() {
  const versions = useApi<Version[]>("/api/versions");
  const [stage, setStage] = useState<string>("");

  return (
    <>
      <div className="page-head">
        <h1>Leaderboard</h1>
        <span className="muted">Strategy candidates (code version + parameters) by stage. Metrics are from the G1 run on the tuning period, or the latest run.</span>
      </div>
      <Loading state={versions}>
        {(vs) => {
          if (!vs.length)
            return (
              <div className="card">
                No candidates yet. Run <span className="mono">incubator backtest ma_cross</span> or a sweep, then reload.
              </div>
            );
          const counts = Object.fromEntries(STAGES.map((s) => [s, vs.filter((v) => v.stage === s).length]));
          const shown = ORDER.filter((s) => (stage ? s === stage : true));
          return (
            <div className="stack">
              <div className="row">
                <label>
                  Stage
                  <select value={stage} onChange={(e) => setStage(e.target.value)}>
                    <option value="">all</option>
                    {STAGES.map((s) => (
                      <option key={s} value={s}>
                        {s} ({counts[s]})
                      </option>
                    ))}
                  </select>
                </label>
                <span className="muted">{vs.length} candidates</span>
              </div>
              {shown.map((s) => {
                const rows = vs.filter((v) => v.stage === s).sort((a, b) => (b.metrics.sharpe ?? -1e9) - (a.metrics.sharpe ?? -1e9));
                if (!rows.length) return null;
                return (
                  <section key={s}>
                    <h2>
                      <StageBadge stage={s} /> {rows.length}
                    </h2>
                    <div className="table-wrap">
                      <table>
                        <thead>
                          <tr>
                            <th>#</th>
                            <th>Strategy</th>
                            <th>Market</th>
                            <Th num label="Return" />
                            <Th num label="CAGR" />
                            <Th num label="Max DD" />
                            <Th num label="Sharpe" />
                            <Th num label="PF" />
                            <Th num label="Win rate" />
                            <Th num label="Trades" />
                            <th>Run</th>
                            <th>Parameters</th>
                          </tr>
                        </thead>
                        <tbody>
                          {rows.map((v) => (
                            <tr key={v.id}>
                              <td>
                                <VersionLink id={v.id}>#{v.id}</VersionLink>
                              </td>
                              <td>
                                <VersionLink id={v.id}>
                                  {v.strategy} v{v.version}
                                </VersionLink>{" "}
                                <span className="muted mono">{v.source_hash.slice(0, 7)}</span>
                              </td>
                              <td>
                                {v.symbol} {v.timeframe}
                              </td>
                              {COLS.map((c) => (
                                <Num key={c} name={c} v={v.metrics[c]} />
                              ))}
                              <td>
                                {v.ref_run ? <RunLink id={v.ref_run}>{v.ref_purpose}</RunLink> : "–"} <span className="muted">/ {v.n_runs}</span>
                              </td>
                              <td className="mono muted">{fmtParams(v.params)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </section>
                );
              })}
              <Glossary terms={["Return", "CAGR", "Max DD", "Sharpe", "PF", "Win rate", "Trades"]} />
              <p className="muted">
                Promote with <span className="mono">incubator promote &lt;id&gt;</span>; every gate check shows on the candidate page. See also <Link href="/runs/">all runs</Link>.
              </p>
            </div>
          );
        }}
      </Loading>
    </>
  );
}
