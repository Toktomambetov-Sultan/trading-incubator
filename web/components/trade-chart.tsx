"use client";

import {
  AreaSeries,
  BarSeries,
  BaselineSeries,
  CandlestickSeries,
  ColorType,
  CrosshairMode,
  HistogramSeries,
  LineSeries,
  LineStyle,
  LineType,
  createChart,
  createSeriesMarkers,
  type IChartApi,
  type IPrimitivePaneRenderer,
  type IPrimitivePaneView,
  type ISeriesApi,
  type ISeriesMarkersPluginApi,
  type ISeriesPrimitive,
  type IPriceLine,
  type Logical,
  type SeriesAttachedParameter,
  type SeriesMarker,
  type SeriesType,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { type ChartCandles, type Equity, type Indicators, type PaperPosition, type Trade, api } from "@/lib/api";
import { type Bar, BRICK_TYPES, type ChartType, type DisplayBar, TF_MS, autoBoxSize, lastAtOrBefore, mergeBars, stepAt, toDisplay } from "@/lib/chartdata";
import { fmtLevel, fmtPrice, fmtTs } from "@/lib/format";
import { type Theme, useTheme } from "@/lib/theme";

const PAGE = 1500; // bars per request
const RAW_FIELDS = new Set(["open", "high", "low", "close", "volume"]);
const EDGE = 40; // load more when the view is this close to the loaded edge

export type Focus = { entry: number; exit: number; nonce: number };

type Props = {
  symbol: string;
  tf: string;
  type: ChartType;
  box: number | null; // brick size; null = automatic
  lines: number; // line-break lines
  trades: Trade[];
  selected: number | null;
  onSelect: (i: number | null) => void;
  runId: string | null;
  runTf: string | null;
  showIndicators: boolean;
  showVolume: boolean;
  showTrades: boolean;
  equity: Equity | null;
  position: PaperPosition | null;
  anchor: number | null; // initial window ends here (ms); null = the latest bar
  focus: Focus | null;
  onAutoBox?: (box: number) => void;
};

type Box = { i0: number; i1: number; p0: number; p1: number; win: boolean; selected: boolean };

/** Shaded entry -> exit rectangles, drawn under the candles. */
class TradeBoxes implements ISeriesPrimitive<Time> {
  boxes: Box[] = [];
  colors = { win: "#257de0", loss: "#ec4647", text: "#191919" };
  private p: SeriesAttachedParameter<Time, SeriesType> | null = null;

  attached(p: SeriesAttachedParameter<Time, SeriesType>) {
    this.p = p;
  }
  detached() {
    this.p = null;
  }
  set(boxes: Box[]) {
    this.boxes = boxes;
    this.p?.requestUpdate();
  }
  updateAllViews() {}
  paneViews(): IPrimitivePaneView[] {
    const self = this;
    const renderer: IPrimitivePaneRenderer = {
      draw() {},
      drawBackground(target) {
        const p = self.p;
        if (!p) return;
        const ts = p.chart.timeScale();
        target.useBitmapCoordinateSpace(({ context: ctx, horizontalPixelRatio: hr, verticalPixelRatio: vr }) => {
          const half = Math.max(1, ts.options().barSpacing / 2);
          for (const b of self.boxes) {
            const x0 = ts.logicalToCoordinate(b.i0 as Logical);
            const x1 = ts.logicalToCoordinate(b.i1 as Logical);
            const y0 = p.series.priceToCoordinate(b.p0);
            const y1 = p.series.priceToCoordinate(b.p1);
            if (x0 === null || x1 === null || y0 === null || y1 === null) continue;
            const c = b.win ? self.colors.win : self.colors.loss;
            const left = (x0 - half) * hr;
            const width = Math.max(2, (x1 - x0 + 2 * half) * hr);
            const top = Math.min(y0, y1) * vr;
            const height = Math.max(1, Math.abs(y1 - y0) * vr);
            ctx.fillStyle = c + (b.selected ? "40" : "1f");
            ctx.fillRect(left, top, width, height);
            ctx.strokeStyle = c;
            ctx.lineWidth = (b.selected ? 2 : 1) * hr;
            ctx.setLineDash(b.selected ? [] : [4 * hr, 3 * hr]);
            ctx.strokeRect(left, top, width, height);
            // entry -> exit path
            ctx.setLineDash([2 * hr, 2 * hr]);
            ctx.strokeStyle = self.colors.text;
            ctx.lineWidth = hr;
            ctx.beginPath();
            ctx.moveTo(x0 * hr, y0 * vr);
            ctx.lineTo(x1 * hr, y1 * vr);
            ctx.stroke();
            ctx.setLineDash([]);
          }
        });
      },
    };
    return [{ zOrder: () => "bottom", renderer: () => renderer }];
  }
}

function chartOptions(t: Theme) {
  return {
    autoSize: true,
    layout: {
      background: { type: ColorType.Solid, color: t.surface },
      textColor: t.textSecondary,
      fontFamily: "inherit",
      fontSize: 12,
      attributionLogo: false,
      panes: { separatorColor: t.border, separatorHoverColor: t.grid },
    },
    grid: { vertLines: { color: t.grid }, horzLines: { color: t.grid } },
    rightPriceScale: { borderColor: t.border },
    timeScale: { borderColor: t.border, timeVisible: true, secondsVisible: false, rightOffset: 6, minBarSpacing: 0.3 },
    crosshair: { mode: CrosshairMode.Normal },
  };
}

function addMain(chart: IChartApi, type: ChartType, t: Theme): ISeriesApi<SeriesType> {
  const common = { priceLineVisible: false, lastValueVisible: true };
  switch (type) {
    case "bars":
      return chart.addSeries(BarSeries, { ...common, upColor: t.blue, downColor: t.red, thinBars: false });
    case "line":
    case "step":
      return chart.addSeries(LineSeries, { ...common, color: t.blue, lineWidth: 2, lineType: type === "step" ? LineType.WithSteps : LineType.Simple });
    case "area":
      return chart.addSeries(AreaSeries, { ...common, lineColor: t.blue, topColor: t.blue + "55", bottomColor: t.blue + "05", lineWidth: 2 });
    case "baseline":
      return chart.addSeries(BaselineSeries, {
        ...common,
        topLineColor: t.blue,
        topFillColor1: t.blue + "40",
        topFillColor2: t.blue + "05",
        bottomLineColor: t.red,
        bottomFillColor1: t.red + "05",
        bottomFillColor2: t.red + "40",
        lineWidth: 2,
      });
    default:
      return chart.addSeries(CandlestickSeries, {
        ...common,
        upColor: t.blue,
        downColor: t.red,
        borderUpColor: t.blue,
        borderDownColor: t.red,
        wickUpColor: t.blue,
        wickDownColor: t.red,
        borderVisible: true,
      });
  }
}

function mainData(type: ChartType, bars: DisplayBar[], t: Theme) {
  if (type === "line" || type === "step" || type === "area" || type === "baseline")
    return bars.map((b) => ({ time: b.time as UTCTimestamp, value: b.close }));
  if (type === "hollow")
    return bars.map((b) => {
      const c = b.up ? t.blue : t.red;
      return { time: b.time as UTCTimestamp, open: b.open, high: b.high, low: b.low, close: b.close, color: b.hollow ? "rgba(0,0,0,0)" : c, borderColor: c, wickColor: c };
    });
  return bars.map((b) => ({ time: b.time as UTCTimestamp, open: b.open, high: b.high, low: b.low, close: b.close }));
}

const REASON: Record<string, string> = { stop_loss: "SL", take_profit: "TP", liquidation: "LIQ", order: "exit", end: "end" };

function toBars(c: ChartCandles): Bar[] {
  return c.ts.map((ts, i) => ({ ts, open: c.open[i], high: c.high[i], low: c.low[i], close: c.close[i], volume: c.volume[i] }));
}

export function TradeChart(props: Props) {
  const { symbol, tf, type, box, lines, trades, selected, onSelect, runId, runTf, showIndicators, showVolume, showTrades, equity, position, anchor, focus, onAutoBox } = props;
  const theme = useTheme();
  const el = useRef<HTMLDivElement>(null);
  const barMs = TF_MS[tf];

  // ----- data: candles, loaded page by page -----
  const [raw, setRaw] = useState<Bar[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const meta = useRef({ hasMore: false, lastTs: 0, busy: false, key: "" });
  const pendingView = useRef<"end" | Focus | null>("end");

  const fetchPage = useCallback(
    async (end: number | null) => {
      const q = new URLSearchParams({ symbol, tf, limit: String(PAGE) });
      if (end !== null) q.set("end", String(Math.floor(end)));
      return api<ChartCandles>(`/api/chart/candles?${q}`);
    },
    [symbol, tf],
  );

  const loadWindow = useCallback(
    (end: number | null) => {
      const key = `${symbol}|${tf}|${end}`;
      meta.current.key = key;
      meta.current.busy = true;
      setLoading(true);
      fetchPage(end)
        .then((c) => {
          if (meta.current.key !== key) return;
          meta.current.hasMore = c.has_more;
          meta.current.lastTs = c.last_ts;
          setRaw(toBars(c));
          setError(null);
        })
        .catch((e: Error) => meta.current.key === key && setError(e.message))
        .finally(() => {
          if (meta.current.key === key) {
            meta.current.busy = false;
            setLoading(false);
          }
        });
    },
    [fetchPage, symbol, tf],
  );

  const rawRef = useRef(raw);
  rawRef.current = raw;

  const loadMore = useCallback(
    (dir: "before" | "after") => {
      const cur = rawRef.current;
      if (meta.current.busy || !cur.length) return;
      if (dir === "before" && !meta.current.hasMore) return;
      const last = cur[cur.length - 1].ts;
      if (dir === "after" && last + barMs > meta.current.lastTs) return;
      const key = meta.current.key;
      meta.current.busy = true;
      setLoading(true);
      fetchPage(dir === "before" ? cur[0].ts - 1 : last + PAGE * barMs)
        .then((c) => {
          if (meta.current.key !== key) return;
          if (dir === "before") meta.current.hasMore = c.has_more;
          meta.current.lastTs = c.last_ts;
          setRaw((r) => mergeBars(r, toBars(c)));
        })
        .catch((e: Error) => setError(e.message))
        .finally(() => {
          meta.current.busy = false;
          setLoading(false);
        });
    },
    [barMs, fetchPage],
  );

  const loadMoreRef = useRef(loadMore);
  loadMoreRef.current = loadMore;

  // a new market or anchor: a fresh window
  useEffect(() => {
    pendingView.current = "end";
    setRaw([]);
    loadWindow(anchor);
  }, [loadWindow, anchor]);

  // ----- display bars for the chosen chart type -----
  const auto = useMemo(() => autoBoxSize(raw), [raw]);
  useEffect(() => onAutoBox?.(auto), [auto, onAutoBox]);
  const display = useMemo(() => toDisplay(raw, type, barMs, box ?? auto, lines), [raw, type, barMs, box, auto, lines]);
  const displayRef = useRef(display);
  displayRef.current = display;
  const srcs = useMemo(() => display.map((d) => d.src), [display]);

  // ----- indicators for the loaded range -----
  const [ind, setInd] = useState<Indicators | null>(null);
  const first = raw.length ? raw[0].ts : null;
  const lastRaw = raw.length ? raw[raw.length - 1].ts : null;
  useEffect(() => {
    if (!runId || !showIndicators || first === null || lastRaw === null) return setInd(null);
    let alive = true;
    const t = setTimeout(() => {
      const q = new URLSearchParams({ start: String(first), end: String(lastRaw + barMs - 1), tf, limit: "100000" });
      api<Indicators>(`/api/runs/${runId}/indicators?${q}`)
        .then((d) => alive && setInd(d))
        .catch(() => alive && setInd(null));
    }, 250);
    return () => {
      alive = false;
      clearTimeout(t);
    };
  }, [runId, showIndicators, first, lastRaw, tf, barMs]);

  const indLines = useMemo(() => {
    if (!ind || !runTf) return [];
    const step = Math.max(TF_MS[runTf] ?? barMs, barMs);
    // a strategy may expose raw prices (e.g. "close") for its own use: the chart already shows them
    return ind.series
      .filter((s) => !RAW_FIELDS.has(s.name))
      .map((s, k) => ({ name: s.name, overlay: s.overlay, k, values: stepAt(ind.ts, s.values, step, display) }));
  }, [ind, runTf, barMs, display]);

  const eqValues = useMemo(() => (equity && equity.ts.length ? stepAt(equity.ts, equity.equity, 0, display) : null), [equity, display]);

  // ----- the chart itself -----
  const chartRef = useRef<IChartApi | null>(null);
  const mainRef = useRef<ISeriesApi<SeriesType> | null>(null);
  const volRef = useRef<ISeriesApi<"Histogram"> | null>(null);
  const boxesRef = useRef<TradeBoxes | null>(null);
  const markersRef = useRef<ISeriesMarkersPluginApi<Time> | null>(null);
  const viewRef = useRef<{ from: number; to: number; span: number } | null>(null);
  // true while this component moves the view itself (setData, restoring a view):
  // range events then are not the user scrolling, so they must not load pages
  const applying = useRef(false);
  const [gen, setGen] = useState(0);
  const [hover, setHover] = useState<number | null>(null);
  const [visEnd, setVisEnd] = useState<number | null>(null);
  const selectRef = useRef(onSelect);
  selectRef.current = onSelect;
  const tradeIdx = useRef<{ i0: number; i1: number }[]>([]);
  // series of the current chart only: emptied when the chart is rebuilt
  const lineRefs = useRef<ISeriesApi<"Line">[]>([]);
  const eqRef = useRef<ISeriesApi<"Area"> | null>(null);

  useEffect(() => {
    if (!el.current) return;
    const chart = createChart(el.current, chartOptions(theme));
    const main = addMain(chart, type, theme);
    const vol = chart.addSeries(HistogramSeries, { priceScaleId: "vol", priceFormat: { type: "volume" }, lastValueVisible: false, priceLineVisible: false });
    chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
    const boxes = new TradeBoxes();
    main.attachPrimitive(boxes);
    chartRef.current = chart;
    mainRef.current = main;
    volRef.current = vol;
    boxesRef.current = boxes;
    markersRef.current = createSeriesMarkers(main, []);

    chart.timeScale().subscribeVisibleLogicalRangeChange((r) => {
      const d = displayRef.current;
      if (!r || !d.length) return;
      const a = d[Math.max(0, Math.min(d.length - 1, Math.floor(r.from)))];
      const b = d[Math.max(0, Math.min(d.length - 1, Math.ceil(r.to)))];
      viewRef.current = { from: a.src, to: b.src, span: r.to - r.from };
      setVisEnd(Math.min(d.length - 1, Math.floor(r.to)));
      if (applying.current) return; // the view moved by code, not by the user
      if (r.from < EDGE) loadMoreRef.current("before");
      if (r.to > d.length - EDGE) loadMoreRef.current("after");
    });
    chart.subscribeCrosshairMove((p) => setHover(p.logical === undefined || p.logical === null ? null : Math.round(p.logical)));
    chart.subscribeClick((p) => {
      if (p.logical === undefined || p.logical === null) return;
      const i = p.logical;
      let best: number | null = null;
      let bestW = Infinity;
      tradeIdx.current.forEach((t, k) => {
        if (t.i0 - 0.5 <= i && i <= t.i1 + 0.5 && t.i1 - t.i0 < bestW) {
          best = k;
          bestW = t.i1 - t.i0;
        }
      });
      if (best !== null) selectRef.current(best);
    });
    setGen((g) => g + 1);
    return () => {
      chartRef.current = null;
      mainRef.current = null;
      volRef.current = null;
      lineRefs.current = [];
      eqRef.current = null;
      chart.remove();
    };
  }, [theme, type]);

  // main data, volume, trades, and the view
  useEffect(() => {
    const chart = chartRef.current;
    const main = mainRef.current;
    const vol = volRef.current;
    if (!chart || !main || !vol) return;
    const saved = viewRef.current;
    applying.current = true;
    // range events can arrive on the next frames; stop ignoring them after that
    let frame = requestAnimationFrame(() => {
      frame = requestAnimationFrame(() => {
        applying.current = false;
      });
    });
    main.setData(mainData(type, display, theme));
    const brick = BRICK_TYPES.includes(type);
    vol.setData(showVolume && !brick ? display.map((b) => ({ time: b.time as UTCTimestamp, value: b.volume, color: (b.up ? theme.blue : theme.red) + "55" })) : []);
    if (type === "baseline" && display.length) {
      const r = chart.timeScale().getVisibleLogicalRange();
      const i = r ? Math.max(0, Math.min(display.length - 1, Math.floor(r.from))) : 0;
      main.applyOptions({ baseValue: { type: "price", price: display[i].close } });
    }

    // trades: markers and boxes on the bars they happened in
    const idx = trades.map((t) => ({ i0: Math.max(0, lastAtOrBefore(srcs, t.entry_ts)), i1: Math.max(0, lastAtOrBefore(srcs, t.exit_ts)) }));
    tradeIdx.current = showTrades ? idx : [];
    const visible = (i: number) => showTrades && display.length > 0 && trades[i].exit_ts >= display[0].src && trades[i].entry_ts <= display[display.length - 1].end;
    const markers: SeriesMarker<Time>[] = [];
    const boxes: Box[] = [];
    const labels = trades.length <= 400;
    trades.forEach((tr, k) => {
      if (!visible(k)) return;
      const long = tr.side === "long";
      const sel = k === selected;
      const { i0, i1 } = idx[k];
      boxes.push({ i0, i1, p0: tr.entry_price, p1: tr.exit_price, win: tr.net_pnl >= 0, selected: sel });
      markers.push({
        time: display[i0].time as UTCTimestamp,
        position: long ? "belowBar" : "aboveBar",
        shape: long ? "arrowUp" : "arrowDown",
        color: sel ? theme.text : long ? theme.blue : theme.red,
        size: sel ? 2 : 1,
        text: labels ? (long ? "Long" : "Short") : "",
      });
      markers.push({
        time: display[i1].time as UTCTimestamp,
        position: long ? "aboveBar" : "belowBar",
        shape: "circle",
        color: sel ? theme.text : theme.textSecondary,
        size: sel ? 1.4 : 0.8,
        text: labels ? `${REASON[tr.exit_reason] ?? tr.exit_reason} ${tr.net_pnl >= 0 ? "+" : ""}${tr.net_pnl.toFixed(0)}` : "",
      });
    });
    markers.sort((a, b) => (a.time as number) - (b.time as number));
    markersRef.current?.setMarkers(markers);
    if (boxesRef.current) {
      boxesRef.current.colors = { win: theme.blue, loss: theme.red, text: theme.textSecondary };
      boxesRef.current.set(boxes);
    }

    // where to look
    const release = () => cancelAnimationFrame(frame);
    if (!display.length) {
      release();
      applying.current = false;
      return;
    }
    const ts = chart.timeScale();
    const n = display.length;
    const pv = pendingView.current;
    if (pv && pv !== "end") {
      if (pv.entry >= display[0].src && pv.exit <= display[n - 1].end) {
        const a = Math.max(0, lastAtOrBefore(srcs, pv.entry));
        const b = Math.max(a, lastAtOrBefore(srcs, pv.exit));
        const pad = Math.max(25, (b - a) * 0.6);
        ts.setVisibleLogicalRange({ from: a - pad, to: b + pad });
        pendingView.current = null;
      }
    } else if (pv === "end") {
      ts.setVisibleLogicalRange({ from: n - 160, to: n + 6 });
      pendingView.current = null;
    } else if (saved) {
      const v = saved;
      const a = Math.max(0, lastAtOrBefore(srcs, v.from));
      ts.setVisibleLogicalRange({ from: a, to: a + v.span });
    }
    return () => {
      release();
      applying.current = false;
    };
    // gen: rerun when the chart is rebuilt
  }, [gen, display, srcs, trades, selected, showTrades, showVolume, type, theme]);

  // indicators: overlays on price, the rest in their own pane
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    for (const s of lineRefs.current) chart.removeSeries(s);
    lineRefs.current = [];
    if (eqRef.current) chart.removeSeries(eqRef.current);
    eqRef.current = null;
    let pane = 1;
    if (eqValues) {
      const eq = chart.addSeries(AreaSeries, { lineColor: theme.blue, topColor: theme.blue + "40", bottomColor: theme.blue + "05", lineWidth: 2, priceLineVisible: false, priceFormat: { type: "price", precision: 0, minMove: 1 } }, pane);
      eq.setData(display.flatMap((b, i) => (eqValues[i] === null ? [] : [{ time: b.time as UTCTimestamp, value: eqValues[i] as number }])));
      eqRef.current = eq;
      pane += 1;
    }
    // each oscillator gets its own pane and scale (RSI 0-100 and ATR in price units do not mix)
    let next = pane;
    for (const l of indLines) {
      const at = l.overlay ? 0 : next++;
      const s = chart.addSeries(LineSeries, { color: theme.cat[l.k % theme.cat.length], lineWidth: l.overlay ? 2 : 1, priceLineVisible: false, lastValueVisible: !l.overlay, crosshairMarkerVisible: false }, at);
      s.setData(display.flatMap((b, i) => (l.values[i] === null ? [] : [{ time: b.time as UTCTimestamp, value: l.values[i] as number }])));
      lineRefs.current.push(s);
    }
    const panes = chart.panes();
    if (panes.length > 1) {
      // price keeps about two thirds of the height however many panes there are
      const lower = panes.length - 1;
      panes[0].setStretchFactor(lower === 1 ? 0.75 : 0.62);
      for (const p of panes.slice(1)) p.setStretchFactor((lower === 1 ? 0.25 : 0.38) / lower);
    }
  }, [gen, indLines, eqValues, display, theme]);

  // an open paper position: entry, stop and take-profit lines
  useEffect(() => {
    const main = mainRef.current;
    if (!main || !position || !position.qty) return;
    const made: IPriceLine[] = [];
    const add = (price: number | null, title: string, color: string, style: LineStyle) => {
      if (price) made.push(main.createPriceLine({ price, title, color, lineWidth: 1, lineStyle: style, axisLabelVisible: true }));
    };
    add(position.entry_price, position.qty > 0 ? "Long entry" : "Short entry", theme.text, LineStyle.Solid);
    add(position.stop_loss, "Stop", theme.red, LineStyle.Dashed);
    add(position.take_profit, "Take profit", theme.blue, LineStyle.Dashed);
    return () => made.forEach((l) => main.removePriceLine(l));
  }, [gen, position, theme]);

  // jump to a trade
  useEffect(() => {
    if (!focus) return;
    const r = rawRef.current;
    pendingView.current = focus;
    if (r.length && focus.entry >= r[0].ts && focus.exit <= r[r.length - 1].ts + barMs) {
      setRaw((x) => [...x]); // re-run the view effect on the loaded data
    } else {
      setRaw([]);
      loadWindow(Math.max(focus.exit, focus.entry) + 400 * barMs);
    }
  }, [focus, barMs, loadWindow]);

  // ----- readout -----
  const at = hover ?? visEnd ?? display.length - 1;
  const h = display.length ? display[Math.max(0, Math.min(display.length - 1, at))] : undefined;
  const prev = h ? display[display.indexOf(h) - 1] : undefined;
  const chg = h && prev ? h.close / prev.close - 1 : null;
  const hi = h ? display.indexOf(h) : -1;

  return (
    <div className="tc">
      <div className="tc-readout" aria-live="off">
        {h ? (
          <>
            <span className="muted">{fmtTs(h.src)} UTC</span>
            <span>O {fmtPrice(h.open)}</span>
            <span>H {fmtPrice(h.high)}</span>
            <span>L {fmtPrice(h.low)}</span>
            <span>C {fmtPrice(h.close)}</span>
            {chg !== null && <span className={chg >= 0 ? "pos" : "neg"}>{(chg >= 0 ? "+" : "") + (chg * 100).toFixed(2)}%</span>}
            {!BRICK_TYPES.includes(type) && <span className="muted">Vol {h.volume.toLocaleString("en-US", { maximumFractionDigits: 0 })}</span>}
            {indLines.map((l) => (
              <span key={l.name} className="tc-ind">
                <i className="sw" style={{ background: theme.cat[l.k % theme.cat.length] }} />
                {l.name} {hi >= 0 && l.values[hi] !== null ? fmtLevel(l.values[hi] as number) : "–"}
              </span>
            ))}
            {eqValues && hi >= 0 && eqValues[hi] !== null && <span className="muted">Equity {(eqValues[hi] as number).toLocaleString("en-US", { maximumFractionDigits: 0 })}</span>}
          </>
        ) : (
          <span className="muted">{loading ? "Loading candles…" : " "}</span>
        )}
        {loading && h && <span className="muted">loading…</span>}
      </div>
      {error && <div className="error">Could not load candles: {error}</div>}
      <div ref={el} className="tc-canvas" role="img" aria-label={`${symbol} ${tf} chart with ${trades.length} trades`} />
    </div>
  );
}
