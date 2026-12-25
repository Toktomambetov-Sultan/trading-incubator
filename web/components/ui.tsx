"use client";

import Link from "next/link";
import type { ReactNode } from "react";

import type { Metrics } from "@/lib/api";
import { METRIC_LABELS, fmtMetric, sign } from "@/lib/format";
import { METRIC_HELP, checkHelp, termHelp } from "@/lib/glossary";

export const STAGES = ["backtest", "validation", "paper", "live", "retired"] as const;

export function StageBadge({ stage }: { stage: string }) {
  return <span className={`badge stage-${stage}`}>{stage}</span>;
}

export function Pass({ ok }: { ok: boolean }) {
  // icon + word: never color alone
  return <span className={`pass ${ok ? "ok" : "fail"}`}>{ok ? "✓ pass" : "✕ fail"}</span>;
}

export function Loading<T>({ state, children }: { state: { data: T | null; error: string | null; loading: boolean }; children: (d: T) => ReactNode }) {
  if (state.error) return <div className="error">Could not load: {state.error}</div>;
  if (state.data === null) return <div className="muted">Loading…</div>;
  return <>{children(state.data)}</>;
}

const TILE_METRICS = ["total_return", "cagr", "max_drawdown", "sharpe", "sortino", "calmar", "profit_factor", "win_rate", "trades", "avg_trade", "total_fees", "total_funding", "exposure", "buy_hold_return"];

export function MetricTiles({ metrics, only }: { metrics: Metrics; only?: string[] }) {
  const keys = (only ?? TILE_METRICS).filter((k) => k in metrics);
  return (
    <div className="tiles">
      {keys.map((k) => {
        const v = metrics[k];
        const signed = ["total_return", "cagr", "avg_trade", "buy_hold_return", "total_funding"].includes(k);
        return (
          <div className="tile" key={k}>
            <div className="tile-label">{METRIC_LABELS[k] ?? k}</div>
            <div className={`tile-value ${signed ? sign(v) : ""}`}>{fmtMetric(k, v)}</div>
            {METRIC_HELP[k] && <div className="tile-caption">{METRIC_HELP[k]}</div>}
          </div>
        );
      })}
    </div>
  );
}

export function VersionLink({ id, children }: { id: number; children: ReactNode }) {
  return <Link href={`/version/?id=${id}`}>{children}</Link>;
}

export function RunLink({ id, children }: { id: string; children?: ReactNode }) {
  return <Link href={`/run/?id=${id}`} className="mono">{children ?? id}</Link>;
}

export function Num({ name, v }: { name: string; v: number | null | undefined }) {
  const signed = ["total_return", "cagr", "avg_trade", "buy_hold_return", "net_pnl"].includes(name);
  return <td className={`num ${signed ? sign(v) : ""}`}>{fmtMetric(name, v)}</td>;
}

/** Table header whose description shows on hover (and in the Glossary below the table). */
export function Th({ label, num = false, help }: { label: string; num?: boolean; help?: string }) {
  const text = help ?? termHelp(label);
  return (
    <th className={num ? "num" : undefined}>
      {text ? (
        <span className="has-help" title={text}>
          {label}
        </span>
      ) : (
        label
      )}
    </th>
  );
}

/** A collapsible list of what the columns of a table mean. */
export function Glossary({ terms }: { terms: string[] }) {
  const rows = terms.map((t) => [t, termHelp(t)] as const).filter(([, d]) => d);
  if (!rows.length) return null;
  return (
    <details className="glossary">
      <summary>What do these columns mean?</summary>
      <dl>
        {rows.map(([t, d]) => (
          <div key={t}>
            <dt>{t}</dt>
            <dd>{d}</dd>
          </div>
        ))}
      </dl>
    </details>
  );
}

/** A gate check name, its description, and the check's own detail under it. */
export function CheckName({ name, detail }: { name: string; detail?: string }) {
  const text = checkHelp(name);
  return (
    <>
      <div>{name}</div>
      {text && <div className="check-caption">{text}</div>}
      {detail && <div className="check-detail">{detail}</div>}
    </>
  );
}

/** The caption of a hand-built tile; CSS places it below the value. */
export function TileHelp({ label }: { label: string }) {
  const text = termHelp(label);
  return text ? <div className="tile-caption">{text}</div> : null;
}
