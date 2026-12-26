"use client";

import { useEffect, useState } from "react";

// Reference palette (validated): categorical slots and the blue<->red diverging
// pair, each stepped for its surface. Light surface #ffffff, dark #191919.
export type Theme = {
  dark: boolean;
  surface: string;
  text: string;
  textSecondary: string;
  grid: string;
  border: string;
  blue: string; // series 1 / diverging positive
  red: string; // diverging negative
  neutral: string; // diverging midpoint
  seq: string[]; // sequential blue ramp, light -> dark
  // categorical slots after blue and red (which mark rising/falling): orange,
  // aqua, magenta, violet, yellow, green; used in this fixed order
  cat: string[];
};

const SEQ = ["#cce3fd", "#b6d5f8", "#9dc8f7", "#84b9f3", "#6aabf1", "#519ced", "#338ced", "#257de0", "#2370cd", "#1b64be", "#1757ac", "#0f4a96", "#0e3d7e"];

export const LIGHT: Theme = {
  dark: false,
  surface: "#ffffff",
  text: "#191919",
  textSecondary: "#666666",
  grid: "#ececec",
  border: "#dddddd",
  blue: "#257de0",
  red: "#ec4647",
  neutral: "#efefef",
  seq: SEQ,
  cat: ["#f47230", "#00b894", "#ee7fac", "#6a4ce2", "#f2a600", "#008a17"],
};

export const DARK: Theme = {
  dark: true,
  surface: "#191919",
  text: "#efefef",
  textSecondary: "#9c9c9c",
  grid: "#2a2a2a",
  border: "#333333",
  blue: "#338ced",
  red: "#eb6263",
  neutral: "#383838",
  // on dark, magnitude grows toward the light end
  seq: [...SEQ].reverse(),
  cat: ["#e76624", "#00a888", "#e24d8b", "#9887ef", "#d28e05", "#0aac23"],
};

export function useTheme(): Theme {
  const [dark, setDark] = useState(false);
  useEffect(() => {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    setDark(mq.matches);
    const on = (e: MediaQueryListEvent) => setDark(e.matches);
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  }, []);
  return dark ? DARK : LIGHT;
}

function hexToRgb(h: string): [number, number, number] {
  const n = parseInt(h.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function mix(a: string, b: string, t: number): string {
  const [r1, g1, b1] = hexToRgb(a);
  const [r2, g2, b2] = hexToRgb(b);
  const c = (x: number, y: number) => Math.round(x + (y - x) * t).toString(16).padStart(2, "0");
  return `#${c(r1, r2)}${c(g1, g2)}${c(b1, b2)}`;
}

/** Sequential color for t in [0, 1]. */
export function seqColor(theme: Theme, t: number): string {
  const s = theme.seq;
  const x = Math.min(1, Math.max(0, t)) * (s.length - 1);
  const i = Math.min(s.length - 2, Math.floor(x));
  return mix(s[i], s[i + 1], x - i);
}

/** Diverging color for t in [-1, 1]: red <- neutral -> blue. */
export function divColor(theme: Theme, t: number): string {
  const x = Math.min(1, Math.max(-1, t));
  return x >= 0 ? mix(theme.neutral, theme.blue, x) : mix(theme.neutral, theme.red, -x);
}
