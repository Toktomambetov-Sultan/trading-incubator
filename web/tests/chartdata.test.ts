// Run: npm test   (node's built-in runner; no extra dependency)
import assert from "node:assert/strict";
import { test } from "node:test";

import { type Bar, autoBoxSize, heikinAshi, hollow, lineBreak, mergeBars, rangeBars, renko, stepAt, toDisplay } from "../lib/chartdata.ts";

const H = 3_600_000;
const T0 = 1_640_995_200_000;
const bar = (i: number, o: number, h: number, l: number, c: number): Bar => ({ ts: T0 + i * H, open: o, high: h, low: l, close: c, volume: 1 });
const closes = (cs: number[]) => cs.map((c, i) => bar(i, c, c, c, c));
const strictlyIncreasing = (xs: number[]) => xs.every((x, i) => i === 0 || x > xs[i - 1]);

test("renko adds one brick per box and needs two boxes to reverse", () => {
  const out = renko(closes([100, 105, 131, 125, 111, 99]), H, 10);
  // 100 -> 131: bricks 100-110, 110-120, 120-130; 125 no brick; 111 is not two
  // boxes below 130; 99 is: down bricks 120-110 and 110-100
  assert.deepEqual(
    out.map((b) => [b.open, b.close]),
    [
      [100, 110],
      [110, 120],
      [120, 130],
      [120, 110],
      [110, 100],
    ],
  );
  assert.ok(strictlyIncreasing(out.map((b) => b.time)));
  // the three bricks made by one candle all point back to it
  assert.deepEqual(out.slice(0, 3).map((b) => b.src), [T0 + 2 * H, T0 + 2 * H, T0 + 2 * H]);
  assert.equal(out[3].up, false);
  assert.equal(out[3].src, out[4].src);
});

test("range bars each span exactly the range", () => {
  const bars = [bar(0, 100, 125, 99, 120), bar(1, 120, 121, 95, 96)];
  const out = rangeBars(bars, H, 10);
  // 100 dips to 99, runs to 125 (bars to 109, 119), then falls from 125 to 95
  assert.deepEqual(out.map((b) => b.close), [109, 119, 115, 105, 95]);
  for (const b of out) assert.equal(+(b.high - b.low).toFixed(9), 10);
  // consecutive bars join: each opens where the last closed
  for (let i = 1; i < out.length; i++) assert.equal(out[i].open, out[i - 1].close);
  assert.ok(strictlyIncreasing(out.map((b) => b.time)));
});

test("three-line break reverses only past the last three lines", () => {
  const out = lineBreak(closes([10, 11, 12, 13, 12.5, 10.5, 9.5]), H, 3);
  // up lines 10-11, 11-12, 12-13; 12.5 and 10.5 stay above the 3-line low (10);
  // 9.5 breaks it: a down line from 12 (the last line's bottom) to 9.5
  assert.deepEqual(
    out.map((b) => [b.open, b.close]),
    [
      [10, 11],
      [11, 12],
      [12, 13],
      [12, 9.5],
    ],
  );
});

test("heikin-ashi opens at the midpoint of the previous HA body", () => {
  const out = heikinAshi([bar(0, 10, 12, 9, 11), bar(1, 11, 14, 10, 13)], H);
  assert.equal(out[0].close, 10.5);
  assert.equal(out[0].open, 10.5);
  assert.equal(out[1].open, (out[0].open + out[0].close) / 2);
  assert.equal(out[1].close, 12);
  assert.equal(out[1].high, 14);
});

test("hollow candles colour by the previous close and leave rising bodies empty", () => {
  const out = hollow([bar(0, 10, 11, 9, 10.5), bar(1, 9, 10.2, 8.5, 10)], H);
  // second candle rises (open 9, close 10) but closes below the last close
  assert.equal(out[1].up, false);
  assert.equal(out[1].hollow, true);
});

test("indicator steps are causal: a value shows from its bar's close on", () => {
  const bars = toDisplay([bar(0, 1, 1, 1, 1), bar(1, 1, 1, 1, 1), bar(2, 1, 1, 1, 1)], "candles", H, 1, 3);
  const v = stepAt([T0, T0 + H], [5, 6], H, bars);
  assert.deepEqual(v, [5, 6, 6]);
  // a 4h strategy value is not visible on the 1h bars before the 4h bar closed
  const v4 = stepAt([T0], [7], 4 * H, bars);
  assert.deepEqual(v4, [null, null, null]);
});

test("auto box size is a round number near the median candle range", () => {
  const bars = [bar(0, 100, 103, 100, 101), bar(1, 100, 104, 100, 101), bar(2, 100, 112, 100, 101)];
  assert.equal(autoBoxSize(bars), 5);
});

test("merging pages keeps one copy per timestamp, newest wins", () => {
  const a = [bar(0, 1, 1, 1, 1), bar(1, 2, 2, 2, 2)];
  const b = [bar(1, 3, 3, 3, 3), bar(2, 4, 4, 4, 4)];
  assert.deepEqual(mergeBars(a, b).map((x) => x.open), [1, 3, 4]);
});
