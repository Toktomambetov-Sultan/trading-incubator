"use client";

import {
  AreaSeries,
  CandlestickSeries,
  ColorType,
  CrosshairMode,
  LineSeries,
  createChart,
  createSeriesMarkers,
  type IChartApi,
  type ISeriesApi,
  type LogicalRange,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useRef, useState } from "react";

import type { Candles, Trade } from "@/lib/api";
import { fmtPrice, fmtTs } from "@/lib/format";
import { type Theme, useTheme } from "@/lib/theme";

const sec = (ms: number) => Math.floor(ms / 1000) as UTCTimestamp;

function baseOptions(t: Theme) {
  return {
    autoSize: true,
    layout: {
      background: { type: ColorType.Solid, color: t.surface },
      textColor: t.textSecondary,
      fontFamily: "inherit",
      fontSize: 12,
      attributionLogo: false,
    },
    grid: { vertLines: { color: t.grid }, horzLines: { color: t.grid } },
    rightPriceScale: { borderColor: t.border },
    timeScale: { borderColor: t.border, timeVisible: true, secondsVisible: false, minBarSpacing: 0.05 },
    crosshair: { mode: CrosshairMode.Normal },
  };
}

/** Largest bar time <= ts (bars are sorted). Used to pin trade markers to a bar. */
function snap(barTs: number[], ts: number): number {
  let lo = 0;
  let hi = barTs.length - 1;
  if (ts <= barTs[0]) return barTs[0];
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (barTs[mid] <= ts) lo = mid;
    else hi = mid - 1;
  }
  return barTs[lo];
}

const REASON: Record<string, string> = {
  stop_loss: "SL",
  take_profit: "TP",
  liquidation: "LIQ",
  order: "exit",
  end: "end",
};

/** Candlestick chart with trade entry/exit markers and an OHLC readout. */
export function PriceChart({ candles, trades, height = 380 }: { candles: Candles; trades: Trade[]; height?: number }) {
  const el = useRef<HTMLDivElement>(null);
  const theme = useTheme();
  const [readout, setReadout] = useState<string>("");

  useEffect(() => {
    if (!el.current) return;
    const chart = createChart(el.current, baseOptions(theme));
    const series = chart.addSeries(CandlestickSeries, {
      upColor: theme.blue,
      downColor: theme.red,
      borderVisible: false,
      wickUpColor: theme.blue,
      wickDownColor: theme.red,
      priceLineVisible: false,
    });
    series.setData(
      candles.ts.map((t, i) => ({
        time: sec(t),
        open: candles.open[i],
        high: candles.high[i],
        low: candles.low[i],
        close: candles.close[i],
      })),
    );
    // Text labels only when they stay readable; shapes always carry the meaning.
    const labels = trades.length <= 120;
    const markers: SeriesMarker<Time>[] = [];
    for (const tr of trades) {
      const long = tr.side === "long";
      markers.push({
        time: sec(snap(candles.ts, tr.entry_ts)),
        position: long ? "belowBar" : "aboveBar",
        shape: long ? "arrowUp" : "arrowDown",
        color: theme.text,
        text: labels ? (long ? "Long" : "Short") : "",
      });
      markers.push({
        time: sec(snap(candles.ts, tr.exit_ts)),
        position: long ? "aboveBar" : "belowBar",
        shape: "circle",
        color: theme.textSecondary,
        text: labels ? `${REASON[tr.exit_reason] ?? tr.exit_reason} ${tr.net_pnl >= 0 ? "+" : ""}${tr.net_pnl.toFixed(0)}` : "",
      });
    }
    markers.sort((a, b) => (a.time as number) - (b.time as number));
    createSeriesMarkers(series, markers);
    chart.timeScale().fitContent();
    chart.subscribeCrosshairMove((p) => {
      const d = p.time !== undefined ? (p.seriesData.get(series) as { open: number; high: number; low: number; close: number } | undefined) : undefined;
      if (!d || p.time === undefined) return setReadout("");
      setReadout(
        `${fmtTs((p.time as number) * 1000)}  O ${fmtPrice(d.open)}  H ${fmtPrice(d.high)}  L ${fmtPrice(d.low)}  C ${fmtPrice(d.close)}`,
      );
    });
    return () => chart.remove();
  }, [candles, trades, theme]);

  return (
    <div className="chart-wrap">
      <div className="chart-readout">{readout || " "}</div>
      <div ref={el} style={{ height }} role="img" aria-label={`Price chart of ${candles.symbol} with ${trades.length} trades`} />
    </div>
  );
}

type LineProps = {
  ts: number[];
  values: number[];
  kind: "area" | "line";
  color: "blue" | "red";
  format: (v: number) => string;
  height?: number;
  label: string;
  onChart?: (c: IChartApi | null) => void;
};

/** One series, one axis. Hover shows the value and time. */
export function LineChart({ ts, values, kind, color, format, height = 220, label, onChart }: LineProps) {
  const el = useRef<HTMLDivElement>(null);
  const theme = useTheme();
  const [readout, setReadout] = useState("");

  useEffect(() => {
    if (!el.current) return;
    const chart = createChart(el.current, baseOptions(theme));
    const c = theme[color];
    const priceFormat = { type: "custom" as const, formatter: format, minMove: 0.0001 };
    let series: ISeriesApi<"Area"> | ISeriesApi<"Line">;
    if (kind === "area") {
      series = chart.addSeries(AreaSeries, {
        lineColor: c,
        topColor: c + (color === "red" ? "10" : "55"),
        bottomColor: c + (color === "red" ? "55" : "08"),
        lineWidth: 2,
        priceLineVisible: false,
        priceFormat,
        invertFilledArea: color === "red",
      });
    } else {
      series = chart.addSeries(LineSeries, { color: c, lineWidth: 2, priceLineVisible: false, priceFormat });
    }
    series.setData(ts.map((t, i) => ({ time: sec(t), value: values[i] })));
    chart.timeScale().fitContent();
    chart.subscribeCrosshairMove((p) => {
      const d = p.time !== undefined ? (p.seriesData.get(series) as { value: number } | undefined) : undefined;
      setReadout(d && p.time !== undefined ? `${fmtTs((p.time as number) * 1000)}  ${label} ${format(d.value)}` : "");
    });
    onChart?.(chart);
    return () => {
      onChart?.(null);
      chart.remove();
    };
  }, [ts, values, kind, color, format, theme, label, onChart]);

  return (
    <div className="chart-wrap">
      <div className="chart-readout">{readout || label}</div>
      <div ref={el} style={{ height }} role="img" aria-label={label} />
    </div>
  );
}

const fmtEquity = (v: number) => v.toLocaleString("en-US", { maximumFractionDigits: 0 });
const fmtDd = (v: number) => `${(v * 100).toFixed(1)}%`;

/** Equity and drawdown as two stacked charts with linked zoom. */
export function EquityPanel({ ts, equity, drawdown }: { ts: number[]; equity: number[]; drawdown: number[] }) {
  const charts = useRef<{ eq: IChartApi | null; dd: IChartApi | null }>({ eq: null, dd: null });
  const syncing = useRef(false);

  const link = (which: "eq" | "dd") => (c: IChartApi | null) => {
    charts.current[which] = c;
    if (!c) return;
    c.timeScale().subscribeVisibleLogicalRangeChange((r: LogicalRange | null) => {
      const other = charts.current[which === "eq" ? "dd" : "eq"];
      if (!r || !other || syncing.current) return;
      syncing.current = true;
      other.timeScale().setVisibleLogicalRange(r);
      syncing.current = false;
    });
  };
  const [linkEq] = useState(() => link("eq"));
  const [linkDd] = useState(() => link("dd"));

  if (!ts.length) return <p className="muted">No equity points stored for this run.</p>;
  return (
    <div className="stack">
      <LineChart ts={ts} values={equity} kind="area" color="blue" format={fmtEquity} label="Equity (USDT)" onChart={linkEq} />
      <LineChart ts={ts} values={drawdown} kind="area" color="red" format={fmtDd} label="Drawdown" height={160} onChart={linkDd} />
    </div>
  );
}
