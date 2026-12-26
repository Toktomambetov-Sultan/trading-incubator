// Pure transforms from time candles to what each chart type draws.
//
// Every display bar keeps `src` (the open time of the source candle that made
// it, ms) and `end` (that candle's close time), so trades, indicators and the
// equity curve can be placed on any chart type, including the time-free ones
// (Renko, range bars, line break), whose bars get strictly increasing times.

export type Bar = { ts: number; open: number; high: number; low: number; close: number; volume: number };

export type DisplayBar = {
  time: number; // seconds, strictly increasing (the chart's x key)
  src: number; // ms, open time of the source candle
  end: number; // ms, close time of the source candle
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  up: boolean; // drawn as rising
  hollow?: boolean; // hollow candles: body left empty
};

export const CHART_TYPES = [
  ["candles", "Candles"],
  ["hollow", "Hollow candles"],
  ["heikin", "Heikin-Ashi"],
  ["bars", "OHLC bars"],
  ["line", "Line"],
  ["step", "Step line"],
  ["area", "Area"],
  ["baseline", "Baseline"],
  ["renko", "Renko"],
  ["range", "Range bars"],
  ["linebreak", "Line break"],
] as const;
export type ChartType = (typeof CHART_TYPES)[number][0];

/** Types whose x axis is not time: bars form on price movement. */
export const BRICK_TYPES: ChartType[] = ["renko", "range", "linebreak"];
export const usesBrickSize = (t: ChartType) => t === "renko" || t === "range";

export const TIMEFRAMES = ["1m", "5m", "15m", "30m", "1h", "2h", "4h", "1d", "1w"] as const;
export const TF_MS: Record<string, number> = {
  "1m": 60_000,
  "3m": 180_000,
  "5m": 300_000,
  "15m": 900_000,
  "30m": 1_800_000,
  "1h": 3_600_000,
  "2h": 7_200_000,
  "4h": 14_400_000,
  "6h": 21_600_000,
  "12h": 43_200_000,
  "1d": 86_400_000,
  "1w": 604_800_000,
};

const MAX_BRICKS = 200_000;

class Timeline {
  private last = -Infinity;
  next(srcMs: number): number {
    const t = Math.max(Math.floor(srcMs / 1000), this.last + 1);
    this.last = t;
    return t;
  }
}

function plain(bars: Bar[], barMs: number): DisplayBar[] {
  return bars.map((b) => ({
    time: Math.floor(b.ts / 1000),
    src: b.ts,
    end: b.ts + barMs,
    open: b.open,
    high: b.high,
    low: b.low,
    close: b.close,
    volume: b.volume,
    up: b.close >= b.open,
  }));
}

/** Hollow candles: colour by close vs the previous close, body empty when close > open. */
export function hollow(bars: Bar[], barMs: number): DisplayBar[] {
  return plain(bars, barMs).map((d, i, all) => ({
    ...d,
    up: i === 0 ? d.close >= d.open : d.close >= all[i - 1].close,
    hollow: d.close > d.open,
  }));
}

export function heikinAshi(bars: Bar[], barMs: number): DisplayBar[] {
  const out: DisplayBar[] = [];
  let po = 0;
  let pc = 0;
  bars.forEach((b, i) => {
    const c = (b.open + b.high + b.low + b.close) / 4;
    const o = i === 0 ? (b.open + b.close) / 2 : (po + pc) / 2;
    out.push({
      time: Math.floor(b.ts / 1000),
      src: b.ts,
      end: b.ts + barMs,
      open: o,
      high: Math.max(b.high, o, c),
      low: Math.min(b.low, o, c),
      close: c,
      volume: b.volume,
      up: c >= o,
    });
    po = o;
    pc = c;
  });
  return out;
}

function brick(tl: Timeline, b: Bar, barMs: number, open: number, close: number, high?: number, low?: number): DisplayBar {
  return {
    time: tl.next(b.ts),
    src: b.ts,
    end: b.ts + barMs,
    open,
    close,
    high: high ?? Math.max(open, close),
    low: low ?? Math.min(open, close),
    volume: 0,
    up: close >= open,
  };
}

/** Traditional close-based Renko: a new brick each time the close moves one box
 * beyond the last brick; a reversal needs two boxes from the last brick's end. */
export function renko(bars: Bar[], barMs: number, box: number): DisplayBar[] {
  if (!bars.length || !(box > 0)) return [];
  const tl = new Timeline();
  const out: DisplayBar[] = [];
  let hi = Math.floor(bars[0].close / box) * box;
  let lo = hi;
  for (const b of bars) {
    const c = b.close;
    while (out.length < MAX_BRICKS) {
      if (c >= hi + box) {
        out.push(brick(tl, b, barMs, hi, hi + box));
        lo = hi;
        hi += box;
      } else if (c <= lo - box) {
        out.push(brick(tl, b, barMs, lo, lo - box));
        hi = lo;
        lo -= box;
      } else break;
    }
  }
  return out;
}

/** Range bars: each bar spans exactly `range` from high to low. Each candle is
 * walked open -> nearer extreme -> farther extreme -> close. */
export function rangeBars(bars: Bar[], barMs: number, range: number): DisplayBar[] {
  if (!bars.length || !(range > 0)) return [];
  const tl = new Timeline();
  const out: DisplayBar[] = [];
  let o = bars[0].open;
  let h = o;
  let l = o;
  const walk = (b: Bar, p: number) => {
    // move the current price to p, closing bars each time the range fills
    while (out.length < MAX_BRICKS) {
      if (p > h && p - l >= range) {
        const top = l + range;
        out.push(brick(tl, b, barMs, o, top, top, l));
        o = h = l = top;
      } else if (p < l && h - p >= range) {
        const bottom = h - range;
        out.push(brick(tl, b, barMs, o, bottom, h, bottom));
        o = h = l = bottom;
      } else break;
    }
    h = Math.max(h, p);
    l = Math.min(l, p);
  };
  for (const b of bars) {
    const lowFirst = b.open - b.low <= b.high - b.open;
    for (const p of lowFirst ? [b.open, b.low, b.high, b.close] : [b.open, b.high, b.low, b.close]) walk(b, p);
  }
  return out;
}

/** N-line break on closes: a line continues the trend when the close passes the
 * last line, and reverses when it passes the extreme of the last N lines. */
export function lineBreak(bars: Bar[], barMs: number, n = 3): DisplayBar[] {
  if (!bars.length) return [];
  const tl = new Timeline();
  const out: DisplayBar[] = [];
  const ref = bars[0].close;
  for (const b of bars) {
    const c = b.close;
    if (!out.length) {
      if (c !== ref) out.push(brick(tl, b, barMs, ref, c));
      continue;
    }
    const last = out[out.length - 1];
    const top = Math.max(last.open, last.close);
    const bot = Math.min(last.open, last.close);
    const recent = out.slice(-n);
    const hiN = Math.max(...recent.map((x) => x.high));
    const loN = Math.min(...recent.map((x) => x.low));
    if (last.up) {
      if (c > top) out.push(brick(tl, b, barMs, top, c));
      else if (c < loN) out.push(brick(tl, b, barMs, bot, c));
    } else if (c < bot) out.push(brick(tl, b, barMs, bot, c));
    else if (c > hiN) out.push(brick(tl, b, barMs, top, c));
    if (out.length >= MAX_BRICKS) break;
  }
  return out;
}

/** A round box size near the median candle range: 1, 2, 2.5 or 5 x 10^k. */
export function autoBoxSize(bars: Bar[]): number {
  if (!bars.length) return 1;
  const r = bars.map((b) => b.high - b.low).filter((x) => x > 0).sort((a, b) => a - b);
  const med = r.length ? r[Math.floor(r.length / 2)] : bars[0].close * 0.01;
  const k = Math.pow(10, Math.floor(Math.log10(med)));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * k >= med * 0.75) return +(m * k).toPrecision(6);
  return 10 * k;
}

export function toDisplay(bars: Bar[], type: ChartType, barMs: number, box: number, lines: number): DisplayBar[] {
  switch (type) {
    case "hollow":
      return hollow(bars, barMs);
    case "heikin":
      return heikinAshi(bars, barMs);
    case "renko":
      return renko(bars, barMs, box);
    case "range":
      return rangeBars(bars, barMs, box);
    case "linebreak":
      return lineBreak(bars, barMs, lines);
    default:
      return plain(bars, barMs);
  }
}

/** Index of the last element of sorted `xs` that is <= x, or -1. */
export function lastAtOrBefore(xs: number[], x: number): number {
  let lo = 0;
  let hi = xs.length - 1;
  if (!xs.length || x < xs[0]) return -1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (xs[mid] <= x) lo = mid;
    else hi = mid - 1;
  }
  return lo;
}

/** Value of a step series (ts, values, each valid from ts + stepMs on) at each
 * display bar's close: causal, so a bar never shows a value from its future. */
export function stepAt(ts: number[], values: (number | null)[], stepMs: number, bars: DisplayBar[]): (number | null)[] {
  const known = ts.map((t) => t + stepMs);
  return bars.map((b) => {
    const i = lastAtOrBefore(known, b.end);
    return i < 0 ? null : values[i];
  });
}

/** Merge two sorted candle lists, the newer copy winning on equal ts. */
export function mergeBars(a: Bar[], b: Bar[]): Bar[] {
  const m = new Map<number, Bar>();
  for (const x of a) m.set(x.ts, x);
  for (const x of b) m.set(x.ts, x);
  return [...m.values()].sort((x, y) => x.ts - y.ts);
}
