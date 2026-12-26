"use client";

import { useCallback, useEffect, useState } from "react";

// Served by `incubator dashboard` the API is on the same origin. Under
// `npm run dev` (port 3000) it is the FastAPI server on 127.0.0.1:8000.
export function apiBase(): string {
  if (typeof window !== "undefined" && window.location.port === "3000") {
    return "http://127.0.0.1:8000";
  }
  return "";
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(apiBase() + path, { cache: "no-store", ...init });
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (body?.detail) msg = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* not JSON */
    }
    throw new Error(msg);
  }
  return res.json() as Promise<T>;
}

export type Loadable<T> = { data: T | null; error: string | null; loading: boolean; reload: () => void };

/** Fetch `path` (skipped while null); `refreshMs` re-fetches on an interval. */
export function useApi<T>(path: string | null, refreshMs?: number): Loadable<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(path !== null);
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick((t) => t + 1), []);

  useEffect(() => {
    if (path === null) return;
    let alive = true;
    setLoading(true);
    api<T>(path)
      .then((d) => {
        if (alive) {
          setData(d);
          setError(null);
        }
      })
      .catch((e: Error) => alive && setError(e.message))
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, [path, tick]);

  useEffect(() => {
    if (!refreshMs) return;
    const t = setInterval(reload, refreshMs);
    return () => clearInterval(t);
  }, [refreshMs, reload]);

  return { data, error, loading, reload };
}

// ---------- types (mirror incubator/dashboard/api.py) ----------

export type Metrics = Record<string, number | null>;

export type Version = {
  id: number;
  strategy: string;
  version: string;
  source_hash: string;
  params_hash: string;
  params: Record<string, unknown>;
  symbol: string;
  timeframe: string;
  stage: string;
  created_ts: number;
  updated_ts: number;
  label: string;
  ref_run: string | null;
  ref_purpose: string | null;
  metrics: Metrics;
  n_runs: number;
};

export type GateCheck = { name: string; passed: boolean; value: unknown; threshold: unknown; detail: string };
export type GateResult = { id: number; gate: string; passed: boolean; checks: GateCheck[]; created_ts: number };
export type StageChange = { from_stage: string | null; to_stage: string; reason: string; ts: number };

export type Run = {
  id: string;
  version_id: number;
  kind: string;
  purpose: string;
  symbol: string;
  timeframe: string;
  start_ts: number;
  end_ts: number;
  metrics: Metrics;
  n_trades: number;
  n_rejected: number;
  status: string;
  created_ts: number;
  strategy?: string | null;
  stage?: string | null;
  config?: Record<string, unknown>;
};

export type Quarter = { start_ts: number; end_ts: number; ret: number; pnl: number; holdout: boolean };
export type MarketTypeResult = { label: string; days: number; ret: number; judged: boolean; passed: boolean | null };
export type Season = { month: number; ret: number; pnl: number; years: number };
export type Scorecard = {
  symbol: string;
  quarters: Quarter[];
  stats: Record<string, number | null>;
  market_types: MarketTypeResult[];
  seasons?: Season[]; // reports saved before seasonality have none
  checks: GateCheck[];
  passed: boolean;
};
export type NeighbourResult = { params: Record<string, unknown>; changed: string; total_return: number | null; objective: number | null };
export type RobustnessReport = {
  version_id: number;
  created_ts: number;
  scorecards: Record<string, Scorecard>;
  deflated_sharpe: number | null;
  trials: number;
  neighbours: NeighbourResult[];
  chosen_objective: number | null;
  mc_drawdown_median: number;
  mc_drawdown_p95: number;
  checks: GateCheck[];
  passed: boolean;
  passing_symbols: string[];
};
export type VersionDetail = Version & { stage_history: StageChange[]; gate_checks: GateResult[]; runs: Run[]; robustness: RobustnessReport | null };

export type Trade = {
  symbol: string;
  side: "long" | "short";
  entry_ts: number;
  exit_ts: number;
  qty: number;
  entry_price: number;
  exit_price: number;
  gross_pnl: number;
  fees: number;
  funding: number;
  net_pnl: number;
  exit_reason: string;
  bars_held: number;
};

export type RunDetail = Run & { version: Version | null; trades: Trade[]; config: Record<string, unknown> };
export type Equity = { ts: number[]; equity: number[]; drawdown: number[]; points: number };
export type Candles = {
  symbol: string;
  timeframe: string;
  bar_ms: number;
  merged: number;
  ts: number[];
  open: number[];
  high: number[];
  low: number[];
  close: number[];
};

export type SweepInfo = {
  id: number;
  strategy: string;
  version: string;
  symbol: string;
  timeframe: string;
  start_ts: number;
  end_ts: number;
  method: string;
  objective: string;
  n_points: number;
  seconds: number;
  created_ts: number;
};
export type SweepPoint = { params: Record<string, number | boolean | string>; metrics: Metrics; error: string | null };
export type SweepDetail = SweepInfo & {
  varying: string[];
  ranges: Record<string, { low: number; high: number; step: number | null }>;
  points: SweepPoint[];
};

export type Fold = {
  index: number;
  train_ts: [number, number];
  test_ts: [number, number];
  best_params: Record<string, unknown> | null;
  is_metrics: Metrics;
  oos_metrics: Metrics;
  valid_points: number;
};
export type WalkForward = {
  id: number;
  strategy: string;
  version: string;
  symbol: string;
  timeframe: string;
  start_ts: number;
  end_ts: number;
  config: Record<string, unknown> & { oos_equity?: number[]; oos_equity_ts?: number[] };
  folds: Fold[];
  is_sharpe: number | null;
  oos_sharpe: number | null;
  oos_return: number | null;
  created_ts: number;
};

export type Dataset = {
  category: string;
  symbol: string;
  timeframe: string;
  first_ts: number;
  last_ts: number;
  rows: number;
  gaps: number;
  missing: number;
  updated_at: number;
};

export type Alert = { id: number; ts: number; level: string; source: string; message: string; version_id: number | null };

// ---------- chart workspace (incubator/dashboard/chart.py) ----------

export type ChartSymbol = { symbol: string; stored: string[]; frames: string[] };
export type ChartCandles = {
  symbol: string;
  timeframe: string;
  base: string;
  bar_ms: number;
  has_more: boolean;
  first_ts: number;
  last_ts: number;
  ts: number[];
  open: number[];
  high: number[];
  low: number[];
  close: number[];
  volume: number[];
};
export type IndicatorSeries = { name: string; overlay: boolean; values: (number | null)[] };
export type Indicators = { timeframe: string; ts: number[]; series: IndicatorSeries[] };

export type PaperPosition = { qty: number; entry_price: number; stop_loss: number | null; take_profit: number | null };
export type PaperStrategy = { deployment_id: number; version_id: number; symbol: string; timeframe: string; status: string; run_id: string | null; position: PaperPosition };
export type PaperStatus = {
  runner: { pid: number; ts: number; exchange: string } | null; // null: no runner
  kill_pending: { reason: string; source: string; ts: number } | null;
  strategies: PaperStrategy[];
};
