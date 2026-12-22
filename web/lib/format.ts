export const PCT_METRICS = new Set([
  "total_return",
  "cagr",
  "max_drawdown",
  "win_rate",
  "exposure",
  "buy_hold_return",
]);

export const METRIC_LABELS: Record<string, string> = {
  total_return: "Return",
  cagr: "CAGR",
  max_drawdown: "Max drawdown",
  sharpe: "Sharpe",
  sortino: "Sortino",
  calmar: "Calmar",
  trades: "Trades",
  win_rate: "Win rate",
  profit_factor: "Profit factor",
  avg_trade: "Avg trade",
  total_fees: "Fees",
  total_funding: "Funding",
  exposure: "Exposure",
  final_equity: "Final equity",
  buy_hold_return: "Buy & hold",
  years: "Years",
};

export function fmtMetric(name: string, v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  if (PCT_METRICS.has(name)) return `${(v * 100).toFixed(1)}%`;
  if (name === "trades") return String(Math.round(v));
  if (["final_equity", "total_fees", "total_funding", "avg_trade"].includes(name)) return fmtMoney(v);
  return v.toFixed(2);
}

export function fmtMoney(v: number): string {
  return v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

export function fmtPrice(v: number): string {
  return v.toLocaleString("en-US", { maximumFractionDigits: 6 });
}

export function fmtTs(ms: number, withTime = true): string {
  const d = new Date(ms);
  const iso = d.toISOString();
  return withTime ? `${iso.slice(0, 10)} ${iso.slice(11, 16)}` : iso.slice(0, 10);
}

export function fmtParams(p: Record<string, unknown>): string {
  return Object.entries(p)
    .map(([k, v]) => `${k}=${typeof v === "number" ? +v.toFixed(4) : String(v)}`)
    .join("  ");
}

/** Sign class for coloring text next to a signed number. */
export function sign(v: number | null | undefined): "pos" | "neg" | "" {
  if (v === null || v === undefined || v === 0) return "";
  return v > 0 ? "pos" : "neg";
}
