"use client";

import { Loading, StageBadge, VersionLink } from "@/components/ui";
import { type Version, useApi } from "@/lib/api";
import { fmtParams } from "@/lib/format";

type PaperStatus = { running: boolean; strategies: Version[] };

export default function PaperPage() {
  const st = useApi<PaperStatus>("/api/paper/status", 5000);
  return (
    <>
      <div className="page-head">
        <h1>Paper trading</h1>
        <span className="muted">Strategies in stage paper, run against the Bybit demo account.</span>
      </div>
      <Loading state={st}>
        {(s) => (
          <div className="stack">
            <div className="card">Runner: {s.running ? "running" : "not running"}</div>
            {s.strategies.map((v) => (
              <div className="card" key={v.id}>
                <VersionLink id={v.id}>
                  #{v.id} {v.strategy} v{v.version}
                </VersionLink>{" "}
                <StageBadge stage={v.stage} /> {v.symbol} {v.timeframe} <span className="mono muted">{fmtParams(v.params)}</span>
              </div>
            ))}
          </div>
        )}
      </Loading>
    </>
  );
}
