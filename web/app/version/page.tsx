"use client";

import { useSearchParams } from "next/navigation";
import { Suspense } from "react";

import { ConsistencyPanel } from "@/components/consistency";
import { RunView } from "@/components/run-view";
import { CheckName, Glossary, Loading, Num, Pass, RunLink, StageBadge, Th } from "@/components/ui";
import { type VersionDetail, useApi } from "@/lib/api";
import { fmtParams, fmtTs } from "@/lib/format";

function fmtCheckValue(v: unknown): string {
  if (v === null || v === undefined) return "–";
  if (typeof v === "number") return Number.isInteger(v) ? String(v) : v.toFixed(4);
  return String(v);
}

function VersionPage() {
  const id = useSearchParams().get("id");
  const state = useApi<VersionDetail>(id ? `/api/versions/${id}` : null);
  if (!id) return <div className="error">No candidate id in the address (?id=…).</div>;
  return (
    <Loading state={state}>
      {(v) => (
        <div className="stack">
          <div className="page-head">
            <h1>
              #{v.id} {v.strategy} v{v.version}
            </h1>
            <StageBadge stage={v.stage} />
            <span className="muted">
              {v.symbol} {v.timeframe} · code <span className="mono">{v.source_hash}</span> · params <span className="mono">{v.params_hash}</span>
            </span>
          </div>
          <div className="card mono">{fmtParams(v.params)}</div>

          <div className="grid2">
            <section className="card">
              <h2>Stage history</h2>
              <table>
                <tbody>
                  {v.stage_history.map((h, i) => (
                    <tr key={i}>
                      <td className="muted">{fmtTs(h.ts)}</td>
                      <td>
                        {h.from_stage ?? "–"} → <b>{h.to_stage}</b>
                      </td>
                      <td className="muted">{h.reason}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </section>
            <section className="card">
              <h2>Gate checks</h2>
              {!v.gate_checks.length && <p className="muted">No gate checked yet. Run <span className="mono">incubator promote {v.id}</span>.</p>}
              <div className="stack">
                {[...v.gate_checks].reverse().map((g) => (
                  <div key={g.id}>
                    <div className="row">
                      <b>{g.gate}</b> <Pass ok={g.passed} /> <span className="muted">{fmtTs(g.created_ts)}</span>
                    </div>
                    <table>
                      <tbody>
                        {g.checks.map((c) => (
                          <tr key={c.name}>
                            <td>
                              <Pass ok={c.passed} />
                            </td>
                            <td className="check-cell">
                              <CheckName name={c.name} detail={c.detail} />
                            </td>
                            <td className="num">{fmtCheckValue(c.value)}</td>
                            <td className="muted">{String(c.threshold ?? "")}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ))}
              </div>
            </section>
          </div>

          <section className="section">
            <h2>Consistency and robustness</h2>
            {v.robustness ? (
              <ConsistencyPanel report={v.robustness} symbol={v.symbol} />
            ) : (
              <p className="muted">
                Not checked yet. Run <span className="mono">incubator robustness {v.id}</span> (gate G2 runs it too).
              </p>
            )}
          </section>

          <section className="section">
            <h2>Runs ({v.runs.length})</h2>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Run</th>
                    <th>Kind</th>
                    <th>Purpose</th>
                    <th>Market</th>
                    <th>Period</th>
                    <Th num label="Return" />
                    <Th num label="Max DD" />
                    <Th num label="Sharpe" />
                    <Th num label="Trades" />
                  </tr>
                </thead>
                <tbody>
                  {v.runs.map((r) => (
                    <tr key={r.id}>
                      <td>
                        <RunLink id={r.id} />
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
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Glossary terms={["Return", "Max DD", "Sharpe", "Trades"]} />
          </section>

          {v.ref_run && (
            <section className="section">
              <h2>
                Reference run ({v.ref_purpose}) <RunLink id={v.ref_run} />
              </h2>
              <RunView runId={v.ref_run} compact />
            </section>
          )}
        </div>
      )}
    </Loading>
  );
}

export default function Page() {
  return (
    <Suspense fallback={<div className="muted">Loading…</div>}>
      <VersionPage />
    </Suspense>
  );
}
