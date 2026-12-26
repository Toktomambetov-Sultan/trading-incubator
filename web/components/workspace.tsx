"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";

import { type Focus, TradeChart } from "@/components/trade-chart";
import { Pass, StageBadge } from "@/components/ui";
import { VersionReport } from "@/components/version-report";
import { type ChartSymbol, type Equity, type PaperPosition, type PaperStatus, type RunDetail, type Trade, type Version, type VersionDetail, useApi } from "@/lib/api";
import { CHART_TYPES, type ChartType, TIMEFRAMES, usesBrickSize } from "@/lib/chartdata";
import { METRIC_LABELS, fmtMetric, fmtPrice, fmtTs, sign } from "@/lib/format";
import { METRIC_HELP } from "@/lib/glossary";

const STAGE_ORDER = ["paper", "validation", "backtest", "live", "retired"];
const STAT_KEYS = ["total_return", "cagr", "max_drawdown", "sharpe", "profit_factor", "win_rate", "trades", "exposure", "avg_trade", "buy_hold_return"];

function bySharpe(a: Version, b: Version) {
  return (b.metrics.sharpe ?? -1e9) - (a.metrics.sharpe ?? -1e9);
}

/** Address state: ?v=<version>&run=<run>&tf=<frame>&type=<chart type>&sym=<symbol> */
function useQueryState() {
  const params = useSearchParams();
  const router = useRouter();
  const path = usePathname() || "/";
  const set = useCallback(
    (patch: Record<string, string | null>) => {
      const q = new URLSearchParams(params.toString());
      for (const [k, v] of Object.entries(patch)) {
        if (v === null || v === "") q.delete(k);
        else q.set(k, v);
      }
      router.replace(`${path}?${q.toString()}`, { scroll: false });
    },
    [params, router, path],
  );
  return { get: (k: string) => params.get(k), set };
}

export function Workspace() {
  const q = useQueryState();
  const versions = useApi<Version[]>("/api/versions");
  const symbols = useApi<ChartSymbol[]>("/api/chart/symbols");
  const paper = useApi<PaperStatus>("/api/paper/status", 5000);

  const [leftOpen, setLeftOpen] = useState(true);
  // on a narrow window the strategy list is a drawer: start with it closed
  useEffect(() => {
    if (window.innerWidth < 1100) setLeftOpen(false);
  }, []);
  const [rightOpen, setRightOpen] = useState(true);
  const [report, setReport] = useState<number | null>(null);

  // ----- what is selected -----
  const vs = versions.data ?? [];
  const defaultVersion = useMemo(() => {
    for (const s of STAGE_ORDER) {
      const rows = vs.filter((v) => v.stage === s).sort(bySharpe);
      if (rows.length) return rows[0];
    }
    return null;
  }, [vs]);
  const vid = q.get("v") ?? (defaultVersion ? String(defaultVersion.id) : null);
  const detail = useApi<VersionDetail>(vid ? `/api/versions/${vid}` : null);
  const version = detail.data && String(detail.data.id) === vid ? detail.data : null;
  const runId = q.get("run") ?? version?.ref_run ?? version?.runs[0]?.id ?? null;
  const run = useApi<RunDetail>(runId ? `/api/runs/${runId}` : null);
  const runData = run.data && run.data.id === runId ? run.data : null;

  const symbol = (runData?.symbol ?? q.get("sym") ?? version?.symbol ?? symbols.data?.[0]?.symbol ?? "BTCUSDT").toUpperCase();
  const frames = symbols.data?.find((s) => s.symbol === symbol)?.frames ?? [];
  const wantTf = q.get("tf") ?? runData?.timeframe ?? version?.timeframe ?? "1h";
  const tf = frames.length && !frames.includes(wantTf) ? (frames.includes("1h") ? "1h" : frames[0]) : wantTf;
  const type = (CHART_TYPES.some(([k]) => k === q.get("type")) ? q.get("type") : "candles") as ChartType;
  const boxParam = q.get("box");
  const box = boxParam && +boxParam > 0 ? +boxParam : null;
  const lines = Math.max(2, Math.min(10, Number(q.get("lb") ?? 3) || 3));
  const [autoBox, setAutoBox] = useState(0);

  const [showTrades, setShowTrades] = useState(true);
  const [showInd, setShowInd] = useState(true);
  const [showVol, setShowVol] = useState(true);
  const [showEq, setShowEq] = useState(false);
  const equity = useApi<Equity>(showEq && runId ? `/api/runs/${runId}/equity?max_points=50000` : null);

  const trades = useMemo(() => runData?.trades ?? [], [runData]);
  // the selected trade lives in the address too (&t=<1-based>), so a view can be shared
  const tParam = Number(q.get("t"));
  const [sel, setSel] = useState<number | null>(null);
  const [focus, setFocus] = useState<Focus | null>(null);
  useEffect(() => {
    const i = tParam >= 1 && tParam <= trades.length ? tParam - 1 : null;
    setSel(i);
    if (i !== null) setFocus({ entry: trades[i].entry_ts, exit: trades[i].exit_ts, nonce: Date.now() });
    // only when the run's trades arrive; later picks go through jump()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [trades]);

  const jump = useCallback(
    (i: number | null) => {
      setSel(i);
      q.set({ t: i === null ? null : String(i + 1) });
      if (i === null || !trades[i]) return;
      setFocus({ entry: trades[i].entry_ts, exit: trades[i].exit_ts, nonce: Date.now() });
    },
    [trades, q],
  );
  // after a timeframe change, come back to the selected trade
  useEffect(() => {
    if (sel !== null && trades[sel]) setFocus({ entry: trades[sel].entry_ts, exit: trades[sel].exit_ts, nonce: Date.now() });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tf]);

  const position = useMemo(() => {
    const st = paper.data?.strategies.find((s) => s.run_id && s.run_id === runId);
    return st?.position ?? null;
  }, [paper.data, runId]);

  const pickVersion = (id: number) => {
    q.set({ v: String(id), run: null, t: null });
    if (typeof window !== "undefined" && window.innerWidth < 1100) setLeftOpen(false);
  };

  return (
    <div className={`ws ${leftOpen ? "" : "no-left"} ${rightOpen ? "" : "no-right"}`}>
      <aside className="ws-left" aria-label="Strategies">
        <VersionList versions={vs} error={versions.error} current={vid} onPick={pickVersion} />
      </aside>

      <section className="ws-center">
        <div className="ws-head">
          <button className="icon-btn" onClick={() => setLeftOpen((o) => !o)} aria-pressed={leftOpen} title="Show or hide the strategy list">
            ☰ Strategies
          </button>
          {version ? (
            <>
              <h1 className="ws-title">
                #{version.id} {version.strategy} <span className="muted">v{version.version}</span>
              </h1>
              <StageBadge stage={version.stage} />
              <label>
                Run
                <select value={runId ?? ""} onChange={(e) => q.set({ run: e.target.value, t: null })}>
                  {version.runs.map((r) => (
                    <option key={r.id} value={r.id}>
                      {r.purpose} · {r.symbol} {r.timeframe} · {r.kind} · {r.n_trades} trades
                    </option>
                  ))}
                </select>
              </label>
              <button onClick={() => setReport(version.id)}>Full report</button>
            </>
          ) : (
            <>
              <h1 className="ws-title">Market</h1>
              <label>
                Symbol
                <select value={symbol} onChange={(e) => q.set({ sym: e.target.value })}>
                  {(symbols.data ?? []).map((s) => (
                    <option key={s.symbol}>{s.symbol}</option>
                  ))}
                </select>
              </label>
            </>
          )}
          <button className="icon-btn push" onClick={() => setRightOpen((o) => !o)} aria-pressed={rightOpen} title="Show or hide trade details and statistics">
            Details ☷
          </button>
        </div>

        <div className="toolbar" role="toolbar" aria-label="Chart settings">
          <div className="seg" role="group" aria-label="Timeframe">
            {TIMEFRAMES.map((f) => {
              const ok = !frames.length || frames.includes(f);
              return (
                <button key={f} className={f === tf ? "on" : ""} disabled={!ok} onClick={() => q.set({ tf: f })} title={ok ? `${f} candles` : `No stored data fine enough for ${f} on ${symbol}. Fetch it with: incubator data fetch --symbol ${symbol} --tf ${f === "1w" || f === "1d" ? "1h" : f}`}>
                  {f}
                </button>
              );
            })}
          </div>
          <label>
            Chart
            <select value={type} onChange={(e) => q.set({ type: e.target.value })}>
              {CHART_TYPES.map(([k, label]) => (
                <option key={k} value={k}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          {usesBrickSize(type) && (
            <label title="Price move per brick (Renko) or per bar (range bars). Empty = automatic, about one typical candle.">
              {type === "renko" ? "Box" : "Range"}
              <input type="number" min="0" step="any" className="num-in" placeholder={autoBox ? `auto ${fmtPrice(autoBox)}` : "auto"} value={boxParam ?? ""} onChange={(e) => q.set({ box: e.target.value })} />
            </label>
          )}
          {type === "linebreak" && (
            <label title="A reversal line needs the close to pass the extreme of this many previous lines.">
              Lines
              <input type="number" min="2" max="10" className="num-in short" value={lines} onChange={(e) => q.set({ lb: e.target.value })} />
            </label>
          )}
          <div className="seg" role="group" aria-label="Layers">
            <Toggle on={showTrades} set={setShowTrades} disabled={!runData}>
              Trades
            </Toggle>
            <Toggle on={showInd} set={setShowInd} disabled={!runData}>
              Indicators
            </Toggle>
            <Toggle on={showVol} set={setShowVol}>
              Volume
            </Toggle>
            <Toggle on={showEq} set={setShowEq} disabled={!runData}>
              Equity
            </Toggle>
          </div>
        </div>

        <TradeChart
          symbol={symbol}
          tf={tf}
          type={type}
          box={box}
          lines={lines}
          trades={showTrades ? trades : []}
          selected={sel}
          onSelect={jump}
          runId={runData?.id ?? null}
          runTf={runData?.timeframe ?? null}
          showIndicators={showInd}
          showVolume={showVol}
          showTrades={showTrades}
          equity={showEq ? equity.data : null}
          position={position}
          anchor={runData ? runData.end_ts : null}
          focus={focus}
          onAutoBox={setAutoBox}
        />
      </section>

      <aside className="ws-right" aria-label="Details">
        {runData ? (
          <Details run={runData} version={version} trades={trades} sel={sel} onSelect={jump} position={position} onReport={() => version && setReport(version.id)} />
        ) : (
          <div className="pad muted">{run.error ? `Could not load the run: ${run.error}` : vid ? "Loading…" : "Pick a strategy on the left to see its trades on the chart."}</div>
        )}
      </aside>

      {report !== null && (
        <Modal title={`Candidate #${report}: full report`} onClose={() => setReport(null)}>
          <VersionReport id={String(report)} withRefRun={false} />
        </Modal>
      )}
    </div>
  );
}

function Toggle({ on, set, disabled, children }: { on: boolean; set: (v: boolean) => void; disabled?: boolean; children: ReactNode }) {
  return (
    <button className={on && !disabled ? "on" : ""} aria-pressed={on} disabled={disabled} onClick={() => set(!on)}>
      {children}
    </button>
  );
}

function VersionList({ versions, error, current, onPick }: { versions: Version[]; error: string | null; current: string | null; onPick: (id: number) => void }) {
  const [filter, setFilter] = useState("");
  const f = filter.trim().toLowerCase();
  const shown = versions.filter((v) => !f || `#${v.id} ${v.strategy} ${v.symbol} ${v.timeframe} ${v.stage}`.toLowerCase().includes(f));
  return (
    <div className="vl">
      <input type="search" placeholder="Search strategies…" value={filter} onChange={(e) => setFilter(e.target.value)} aria-label="Search strategies" />
      {error && <div className="error">Could not load: {error}</div>}
      {!versions.length && !error && <p className="muted pad">No candidates yet. Run a backtest or sweep first.</p>}
      {STAGE_ORDER.map((s) => {
        const rows = shown.filter((v) => v.stage === s).sort(bySharpe);
        if (!rows.length) return null;
        return (
          <details key={s} open={s !== "retired" || !!f}>
            <summary>
              <StageBadge stage={s} /> <span className="muted">{rows.length}</span>
            </summary>
            <ul>
              {rows.map((v) => (
                <li key={v.id}>
                  <button className={`vl-item ${String(v.id) === current ? "on" : ""}`} onClick={() => onPick(v.id)} aria-current={String(v.id) === current}>
                    <span className="vl-name">
                      #{v.id} {v.strategy}
                    </span>
                    <span className="vl-sub">
                      {v.symbol} {v.timeframe} · Sharpe {fmtMetric("sharpe", v.metrics.sharpe)} · <span className={sign(v.metrics.total_return)}>{fmtMetric("total_return", v.metrics.total_return)}</span>
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </details>
        );
      })}
    </div>
  );
}

function pnlPct(t: Trade) {
  const notional = Math.abs(t.qty * t.entry_price);
  return notional ? t.net_pnl / notional : 0;
}

function dur(ms: number) {
  const h = ms / 3_600_000;
  return h < 48 ? `${h.toFixed(h < 10 ? 1 : 0)} h` : `${(h / 24).toFixed(1)} d`;
}

function Details({ run, version, trades, sel, onSelect, position, onReport }: { run: RunDetail; version: VersionDetail | null; trades: Trade[]; sel: number | null; onSelect: (i: number | null) => void; position: PaperPosition | null; onReport: () => void }) {
  const t = sel !== null ? trades[sel] : null;
  const pos = position;
  const latestGates = useMemo(() => {
    const m = new Map<string, VersionDetail["gate_checks"][number]>();
    for (const g of version?.gate_checks ?? []) if (!m.has(g.gate) || m.get(g.gate)!.created_ts < g.created_ts) m.set(g.gate, g);
    return [...m.values()].sort((a, b) => a.gate.localeCompare(b.gate));
  }, [version]);
  const wins = trades.filter((x) => x.net_pnl > 0).length;
  // keep the selected row in view inside the list (not the whole page)
  const listRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const box = listRef.current;
    const row = box?.querySelector<HTMLElement>(".trow.on");
    if (!box || !row) return;
    const top = row.offsetTop; // the list is the offset parent (position: relative)
    if (top < box.scrollTop || top + row.offsetHeight > box.scrollTop + box.clientHeight) box.scrollTop = top - box.clientHeight / 2;
  }, [sel]);

  return (
    <div className="details">
      {pos && pos.qty !== 0 && (
        <section className="dcard">
          <h3>Open paper position</h3>
          <dl className="kv">
            <dt>Side</dt>
            <dd>{pos.qty > 0 ? "Long" : "Short"} {Math.abs(pos.qty)}</dd>
            <dt>Entry</dt>
            <dd>{fmtPrice(pos.entry_price)}</dd>
            <dt>Stop</dt>
            <dd>{pos.stop_loss ? fmtPrice(pos.stop_loss) : "–"}</dd>
            <dt>Take profit</dt>
            <dd>{pos.take_profit ? fmtPrice(pos.take_profit) : "–"}</dd>
          </dl>
        </section>
      )}

      <section className="dcard">
        <div className="dhead">
          <h3>{t ? `Trade ${sel! + 1} of ${trades.length}` : `${trades.length} trades`}</h3>
          <div className="seg small">
            <button disabled={!trades.length || sel === 0} onClick={() => onSelect(sel === null ? 0 : Math.max(0, sel - 1))} aria-label="Previous trade">
              ‹ Prev
            </button>
            <button disabled={!trades.length || sel === trades.length - 1} onClick={() => onSelect(sel === null ? trades.length - 1 : Math.min(trades.length - 1, sel + 1))} aria-label="Next trade">
              Next ›
            </button>
          </div>
        </div>
        {t ? (
          <>
            <div className="trade-head">
              <span className={`badge side-${t.side}`}>{t.side === "long" ? "▲ Long" : "▼ Short"}</span>
              <span className={`big ${sign(t.net_pnl)}`}>
                {t.net_pnl >= 0 ? "+" : ""}
                {t.net_pnl.toFixed(2)} USDT
              </span>
              <span className={sign(t.net_pnl)}>
                ({pnlPct(t) >= 0 ? "+" : ""}
                {(pnlPct(t) * 100).toFixed(2)}%)
              </span>
            </div>
            <dl className="kv">
              <dt>Entry</dt>
              <dd>
                {fmtTs(t.entry_ts)} @ {fmtPrice(t.entry_price)}
              </dd>
              <dt>Exit</dt>
              <dd>
                {fmtTs(t.exit_ts)} @ {fmtPrice(t.exit_price)}
              </dd>
              <dt>Held</dt>
              <dd>
                {dur(t.exit_ts - t.entry_ts)} · {t.bars_held} bars
              </dd>
              <dt title="Why the position was closed">Exit reason</dt>
              <dd>{t.exit_reason.replace("_", " ")}</dd>
              <dt>Size</dt>
              <dd>{t.qty}</dd>
              <dt>Gross</dt>
              <dd className={sign(t.gross_pnl)}>{t.gross_pnl.toFixed(2)}</dd>
              <dt>Fees · funding</dt>
              <dd>
                {t.fees.toFixed(2)} · {t.funding.toFixed(2)}
              </dd>
            </dl>
            <p className="muted small-note">Stop and take-profit levels are not stored for backtest trades; the box spans entry to exit price.</p>
          </>
        ) : (
          <p className="muted">Click a trade on the chart or in the list, or use Prev / Next.</p>
        )}
      </section>

      <details className="dcard" open>
        <summary>
          <h3>Trade list</h3> <span className="muted">{wins} won · {trades.length - wins} lost</span>
        </summary>
        <div className="tlist" role="list" ref={listRef}>
          {trades.map((x, i) => (
            <button key={i} role="listitem" className={`trow ${i === sel ? "on" : ""}`} onClick={() => onSelect(i)}>
              <span className="muted">{i + 1}</span>
              <span>{x.side === "long" ? "▲" : "▼"}</span>
              <span>{fmtTs(x.entry_ts, false)}</span>
              <span className={`num ${sign(x.net_pnl)}`}>
                {pnlPct(x) >= 0 ? "+" : ""}
                {(pnlPct(x) * 100).toFixed(2)}%
              </span>
            </button>
          ))}
        </div>
      </details>

      <details className="dcard" open>
        <summary>
          <h3>Run statistics</h3> <span className="muted">{run.purpose}</span>
        </summary>
        <p className="muted small-note">
          {run.symbol} {run.timeframe} · {fmtTs(run.start_ts, false)} → {fmtTs(run.end_ts, false)}
        </p>
        <dl className="stats">
          {STAT_KEYS.filter((k) => k in run.metrics).map((k) => (
            <div key={k} title={METRIC_HELP[k]}>
              <dt className="has-help">{METRIC_LABELS[k] ?? k}</dt>
              <dd className={["total_return", "cagr", "avg_trade", "buy_hold_return"].includes(k) ? sign(run.metrics[k]) : ""}>{fmtMetric(k, run.metrics[k])}</dd>
            </div>
          ))}
        </dl>
      </details>

      {version && (
        <details className="dcard">
          <summary>
            <h3>Gates and robustness</h3>
          </summary>
          {!latestGates.length && <p className="muted">No gate checked yet.</p>}
          <ul className="gates">
            {latestGates.map((g) => {
              const failed = g.checks.filter((c) => !c.passed).length;
              return (
                <li key={g.gate}>
                  <b>{g.gate}</b> <Pass ok={g.passed} /> <span className="muted">{failed ? `${failed} of ${g.checks.length} checks failed` : `${g.checks.length} checks`}</span>
                </li>
              );
            })}
            {version.robustness && (
              <li>
                <b>Consistency</b> <Pass ok={version.robustness.passed} /> <span className="muted">passing on {version.robustness.passing_symbols.join(", ") || "no symbol"}</span>
              </li>
            )}
          </ul>
          <button onClick={onReport}>Open the full report</button>
        </details>
      )}
    </div>
  );
}

function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  useEffect(() => {
    const on = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", on);
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      window.removeEventListener("keydown", on);
      document.body.style.overflow = prev;
    };
  }, [onClose]);
  return (
    <div className="modal-back" onClick={onClose}>
      <div className="modal" role="dialog" aria-modal="true" aria-label={title} onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <b>{title}</b>
          <button onClick={onClose} aria-label="Close">
            ✕ Close
          </button>
        </div>
        <div className="modal-body">{children}</div>
      </div>
    </div>
  );
}
