"use client";

import { Loading } from "@/components/ui";
import { type Alert, useApi } from "@/lib/api";
import { fmtTs } from "@/lib/format";

const ICON: Record<string, string> = { info: "ℹ", warning: "⚠", error: "✕", critical: "⛔" };

export default function AlertsPage() {
  const alerts = useApi<Alert[]>("/api/alerts?limit=500", 10_000);
  return (
    <>
      <div className="page-head">
        <h1>Alerts</h1>
        <span className="muted">Fills, errors, risk-limit and kill-switch events from the paper runner. Refreshes every 10 s.</span>
      </div>
      <Loading state={alerts}>
        {(as) =>
          !as.length ? (
            <div className="card">No alerts.</div>
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Time (UTC)</th>
                    <th>Level</th>
                    <th>Source</th>
                    <th>Message</th>
                  </tr>
                </thead>
                <tbody>
                  {as.map((a) => (
                    <tr key={a.id}>
                      <td className="muted">{fmtTs(a.ts)}</td>
                      <td>
                        {ICON[a.level] ?? ""} {a.level}
                      </td>
                      <td>{a.source}</td>
                      <td style={{ whiteSpace: "normal" }}>{a.message}</td>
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
