"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { RunLink, StageBadge, TileHelp, VersionLink } from "@/components/ui";
import { api, apiBase } from "@/lib/api";
import { fmtMoney, fmtParams, fmtPrice, fmtTs, sign } from "@/lib/format";

type Order = { link_id: string; side: string; type: string; qty: number; price: number | null; stop_loss: number | null; take_profit: number | null; status: string; reason: string; created_ts: number; reduce_only: boolean };
type FillRow = { exec_id: string; link_id: string; side: string; qty: number; price: number; fee: number; exec_type: string; reason: string; ts: number };
type Strat = {
  deployment_id: number;
  version_id: number;
  strategy: string;
  version: string;
  stage: string;
  params: Record<string, unknown>;
  symbol: string;
  timeframe: string;
  status: string;
  status_reason: string;
  run_id: string;
  capital: number;
  position: { qty: number; entry_price: number; stop_loss: number | null; take_profit: number | null };
  wallet: number;
  equity: number;
  realized: number;
  fees: number;
  funding: number;
  n_trades: number;
  last_bar_ts: number;
  last_signals: Record<string, unknown>[];
  open_orders: Order[];
  recent_orders: Order[];
  recent_fills: FillRow[];
};
type Status = {
  runner: { pid: number; ts: number; exchange: string; strategies: number[] } | null;
  kill_pending: { reason: string; source: string; ts: number } | null;
  last_kill: { ts: number; ok: boolean; seconds: number; detail: string } | null;
  strategies: Strat[];
  paper_stage: { id: number; strategy: string; symbol: string; timeframe: string }[];
};

/** Live status: WebSocket push every 2 s, falling back to polling. */
function usePaperStatus(): { data: Status | null; live: boolean; error: string | null } {
  const [data, setData] = useState<Status | null>(null);
  const [live, setLive] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let closed = false;
    let poll: ReturnType<typeof setInterval> | null = null;
    const startPolling = () => {
      if (poll) return;
      const tick = () => api<Status>("/api/paper/status").then(setData).catch((e: Error) => setError(e.message));
      tick();
      poll = setInterval(tick, 3000);
    };
    const base = apiBase() || window.location.origin;
    const ws = new WebSocket(base.replace(/^http/, "ws") + "/api/paper/ws");
    ws.onopen = () => setLive(true);
    ws.onmessage = (m) => {
      setData(JSON.parse(m.data));
      setError(null);
    };
    ws.onerror = () => startPolling();
    ws.onclose = () => {
      setLive(false);
      if (!closed) startPolling();
    };
    return () => {
      closed = true;
      ws.close();
      if (poll) clearInterval(poll);
    };
  }, []);
  return { data, live, error };
}

function KillPanel({ s }: { s: Status }) {
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const asked = useRef(0);
  const kill = async () => {
    if (!window.confirm("Kill switch: cancel every incubator order, close every incubator position on the demo account, and stop the runner?")) return;
    setBusy(true);
    asked.current = Date.now();
    try {
      await api("/api/kill", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ reason: "dashboard kill button" }) });
      setMsg("Kill requested; the runner is flattening everything…");
    } catch (e) {
      setMsg((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const done = s.last_kill;
  return (
    <div className="kill">
      <button className="danger" onClick={kill} disabled={busy || !!s.kill_pending}>
        ⛔ Kill switch
      </button>
      <span className="muted">Cancels all incubator orders, closes all incubator positions, stops the runner. Same as <span className="mono">incubator kill</span>.</span>
      {s.kill_pending && <b>⚠ kill pending ({s.kill_pending.reason})</b>}
      {msg && !s.kill_pending && !(done && done.ts >= asked.current) && <span>{msg}</span>}
      {done && (
        <span>
          Last kill {fmtTs(done.ts)}: {done.ok ? "✓" : "✕"} {done.detail} ({done.seconds.toFixed(1)} s)
        </span>
      )}
    </div>
  );
}

function StrategyCard({ st }: { st: Strat }) {
  const pos = st.position;
  const pnl = st.equity - st.capital;
  return (
    <section className="card stack">
      <div className="row">
        <h2 style={{ margin: 0 }}>
          deployment #{st.deployment_id} ·{" "}
          <VersionLink id={st.version_id}>
            version #{st.version_id} {st.strategy} v{st.version}
          </VersionLink>{" "}
          · {st.symbol}
        </h2>
        <StageBadge stage={st.stage} />
        <span className={`badge`}>
          {st.status === "running" ? "● running" : st.status === "paused" ? "‖ paused" : st.status === "error" ? "✕ error" : "■ stopped"}
        </span>
        <span className="muted">
          {st.symbol} {st.timeframe} · run <RunLink id={st.run_id} /> · last bar {st.last_bar_ts ? fmtTs(st.last_bar_ts) : "–"}
        </span>
      </div>
      {st.status_reason && <div className="muted">⚠ {st.status_reason}</div>}
      <div className="tiles">
        <div className="tile">
          <div className="tile-label">Equity (virtual)</div>
          <TileHelp label="Equity (virtual)" />
          <div className="tile-value">{fmtMoney(st.equity)}</div>
        </div>
        <div className="tile">
          <div className="tile-label">P&amp;L</div>
          <TileHelp label="P&L" />
          <div className={`tile-value ${sign(pnl)}`}>
            {pnl >= 0 ? "+" : ""}
            {fmtMoney(pnl)}
          </div>
        </div>
        <div className="tile">
          <div className="tile-label">Position</div>
          <TileHelp label="Position" />
          <div className="tile-value">{pos.qty === 0 ? "flat" : `${pos.qty > 0 ? "long" : "short"} ${Math.abs(pos.qty)}`}</div>
        </div>
        <div className="tile">
          <div className="tile-label">Entry</div>
          <TileHelp label="Entry" />
          <div className="tile-value">{pos.qty ? fmtPrice(pos.entry_price) : "–"}</div>
        </div>
        <div className="tile">
          <div className="tile-label">Stop-loss</div>
          <TileHelp label="Stop-loss" />
          <div className="tile-value">{pos.stop_loss ? fmtPrice(pos.stop_loss) : "–"}</div>
        </div>
        <div className="tile">
          <div className="tile-label">Trades</div>
          <TileHelp label="Trades" />
          <div className="tile-value">{st.n_trades}</div>
        </div>
        <div className="tile">
          <div className="tile-label">Fees / funding</div>
          <TileHelp label="Fees / funding" />
          <div className="tile-value">
            {fmtMoney(st.fees)} / {fmtMoney(st.funding)}
          </div>
        </div>
      </div>
      <div className="muted mono">{fmtParams(st.params)}</div>
      <div className="grid2">
        <div>
          <h2>Last signals</h2>
          {st.last_signals.length ? (
            <ul className="mono">
              {st.last_signals.map((sg, i) => (
                <li key={i}>{Object.entries(sg).filter(([k]) => k !== "ts").map(([k, v]) => `${k}=${v}`).join(" ")}</li>
              ))}
            </ul>
          ) : (
            <p className="muted">No intent on the last bar.</p>
          )}
          <h2>Open orders ({st.open_orders.length})</h2>
          {!st.open_orders.length && <p className="muted">None.</p>}
          {st.open_orders.map((o) => (
            <div key={o.link_id} className="mono">
              {o.side} {o.qty} {o.type} {o.price ? `@ ${o.price}` : ""} {o.stop_loss ? `SL ${o.stop_loss}` : ""} · {o.status} · {o.link_id}
            </div>
          ))}
        </div>
        <div>
          <h2>Recent fills</h2>
          {!st.recent_fills.length && <p className="muted">None yet.</p>}
          <table>
            <tbody>
              {st.recent_fills.map((f) => (
                <tr key={f.exec_id}>
                  <td className="muted">{fmtTs(f.ts)}</td>
                  <td>{f.side}</td>
                  <td className="num">{f.qty}</td>
                  <td className="num">{fmtPrice(f.price)}</td>
                  <td>{f.reason.replace("_", " ")}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <h2>Recent orders</h2>
          {!st.recent_orders.length && <p className="muted">None yet.</p>}
          <table>
            <tbody>
              {st.recent_orders.map((o) => (
                <tr key={o.link_id}>
                  <td className="muted">{fmtTs(o.created_ts)}</td>
                  <td>
                    {o.side} {o.qty} {o.type}
                  </td>
                  <td>{o.status}</td>
                  <td className="muted">{o.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  );
}

export default function PaperPage() {
  const { data, live, error } = usePaperStatus();
  return (
    <>
      <div className="page-head">
        <h1>Paper trading</h1>
        <span className="muted">Each deployment trades one symbol with its own virtual capital; one version can be deployed on several symbols. {live ? "Live (WebSocket)." : "Polling."}</span>
      </div>
      {error && <div className="error">Could not load: {error}</div>}
      {!data ? (
        <div className="muted">Loading…</div>
      ) : (
        <div className="stack">
          <div className="card row">
            <b>Runner:</b>
            {data.runner ? (
              <span>
                ● running on {data.runner.exchange} (pid {data.runner.pid}), heartbeat {fmtTs(data.runner.ts)}
              </span>
            ) : (
              <span>
                ■ not running. Start it with <span className="mono">incubator paper start</span>.
              </span>
            )}
          </div>
          <KillPanel s={data} />
          {data.strategies.map((st) => (
            <StrategyCard key={st.deployment_id} st={st} />
          ))}
          {!data.strategies.length && (
            <div className="card">
              No paper strategy has run yet. In stage paper:{" "}
              {data.paper_stage.length
                ? data.paper_stage.map((v) => (
                    <Link key={v.id} href={`/version/?id=${v.id}`}>
                      #{v.id} {v.strategy} {v.symbol} {v.timeframe}{" "}
                    </Link>
                  ))
                : "none (promote one with incubator promote)"}
            </div>
          )}
        </div>
      )}
    </>
  );
}
