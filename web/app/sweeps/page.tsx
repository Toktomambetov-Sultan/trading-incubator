"use client";

import Link from "next/link";

import { Loading } from "@/components/ui";
import { type SweepInfo, useApi } from "@/lib/api";
import { fmtTs } from "@/lib/format";

export default function SweepsPage() {
  const sweeps = useApi<SweepInfo[]>("/api/sweeps");
  return (
    <>
      <div className="page-head">
        <h1>Sweeps</h1>
        <span className="muted">Parameter searches on the tuning period (holdout excluded). Open one for its heatmap.</span>
      </div>
      <Loading state={sweeps}>
        {(ss) =>
          !ss.length ? (
            <div className="card">
              No sweeps yet. Run <span className="mono">incubator sweep ma_cross --samples 100</span>.
            </div>
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>#</th>
                    <th>Created</th>
                    <th>Strategy</th>
                    <th>Market</th>
                    <th>Tuning period</th>
                    <th>Method</th>
                    <th className="num">Sets</th>
                    <th className="num">Seconds</th>
                  </tr>
                </thead>
                <tbody>
                  {ss.map((s) => (
                    <tr key={s.id}>
                      <td>
                        <Link href={`/sweep/?id=${s.id}`}>#{s.id}</Link>
                      </td>
                      <td className="muted">{fmtTs(s.created_ts)}</td>
                      <td>
                        <Link href={`/sweep/?id=${s.id}`}>
                          {s.strategy} v{s.version}
                        </Link>
                      </td>
                      <td>
                        {s.symbol} {s.timeframe}
                      </td>
                      <td className="muted">
                        {fmtTs(s.start_ts, false)} → {fmtTs(s.end_ts, false)}
                      </td>
                      <td>{s.method}</td>
                      <td className="num">{s.n_points}</td>
                      <td className="num">{s.seconds.toFixed(1)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )
        }
      </Loading>
    </>
  );
}
