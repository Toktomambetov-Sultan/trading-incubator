"use client";

import { Loading } from "@/components/ui";
import { type Dataset, useApi } from "@/lib/api";
import { fmtTs } from "@/lib/format";

export default function DataPage() {
  const ds = useApi<Dataset[]>("/api/data");
  return (
    <>
      <div className="page-head">
        <h1>Data coverage</h1>
        <span className="muted">
          Stored candles. Update with <span className="mono">incubator data fetch</span>.
        </span>
      </div>
      <Loading state={ds}>
        {(rows) => {
          if (!rows.length) return <div className="card">No data stored yet.</div>;
          const lo = Math.min(...rows.map((r) => r.first_ts));
          const hi = Math.max(...rows.map((r) => r.last_ts));
          const span = Math.max(1, hi - lo);
          return (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Dataset</th>
                    <th className="num">Candles</th>
                    <th>First (UTC)</th>
                    <th>Last (UTC)</th>
                    <th>Coverage {fmtTs(lo, false)} → {fmtTs(hi, false)}</th>
                    <th className="num">Gaps</th>
                    <th className="num">Missing</th>
                    <th>Updated</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={`${r.symbol}-${r.timeframe}`}>
                      <td>
                        {r.category}/{r.symbol}/{r.timeframe}
                      </td>
                      <td className="num">{r.rows.toLocaleString("en-US")}</td>
                      <td>{fmtTs(r.first_ts)}</td>
                      <td>{fmtTs(r.last_ts)}</td>
                      <td>
                        <div className="cover" aria-label="coverage">
                          <span style={{ left: `${((r.first_ts - lo) / span) * 100}%`, width: `${Math.max(0.5, ((r.last_ts - r.first_ts) / span) * 100)}%` }} />
                        </div>
                      </td>
                      <td className="num">{r.gaps === 0 ? "✓ 0" : `⚠ ${r.gaps}`}</td>
                      <td className="num">{r.missing}</td>
                      <td className="muted">{fmtTs(r.updated_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          );
        }}
      </Loading>
    </>
  );
}
