"use client";

import { CheckName, Glossary, Pass, Th, TileHelp } from "@/components/ui";
import type { RobustnessReport, Scorecard, Season } from "@/lib/api";
import { fmtTs } from "@/lib/format";
import { type Theme, useTheme } from "@/lib/theme";

const pct = (v: number | null | undefined, d = 1) => (v === null || v === undefined ? "–" : `${v >= 0 ? "+" : ""}${(v * 100).toFixed(d)}%`);
const quarterName = (ts: number) => {
  const d = new Date(ts);
  return `${d.getUTCFullYear()} Q${Math.floor(d.getUTCMonth() / 3) + 1}`;
};

/** Quarterly returns around a zero line: blue gain, red loss; holdout quarters hatched. */
function QuarterBars({ card, theme }: { card: Scorecard; theme: Theme }) {
  const qs = card.quarters;
  if (!qs.length) return <p className="muted">No full quarter in the data.</p>;
  const W = 640, H = 180, padL = 44, padB = 22, padT = 8;
  const maxAbs = Math.max(0.01, ...qs.map((q) => Math.abs(q.ret)));
  const y = (v: number) => padT + ((maxAbs - v) / (2 * maxAbs)) * (H - padT - padB);
  const slot = (W - padL) / qs.length;
  const bw = Math.max(4, Math.min(36, slot - 4)); // >= 2px surface gap between bars
  const hatch = `hatch-${card.symbol}`;
  const ticks = [maxAbs, maxAbs / 2, 0, -maxAbs / 2, -maxAbs];
  return (
    <svg viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label={`${card.symbol} quarterly returns`} style={{ maxWidth: W }}>
      <defs>
        <pattern id={hatch} width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
          <line x1="0" y1="0" x2="0" y2="6" stroke={theme.surface} strokeWidth="2" />
        </pattern>
      </defs>
      {ticks.map((t) => (
        <g key={t}>
          <line x1={padL} x2={W} y1={y(t)} y2={y(t)} stroke={t === 0 ? theme.textSecondary : theme.grid} strokeWidth={1} />
          <text x={padL - 6} y={y(t) + 4} textAnchor="end" fontSize="10" fill={theme.textSecondary}>
            {pct(t, 0)}
          </text>
        </g>
      ))}
      {qs.map((q, i) => {
        const x = padL + i * slot + (slot - bw) / 2;
        const top = Math.min(y(q.ret), y(0));
        const h = Math.max(1, Math.abs(y(q.ret) - y(0)));
        const fill = q.ret >= 0 ? theme.blue : theme.red;
        return (
          <g key={q.start_ts}>
            <title>{`${quarterName(q.start_ts)}${q.holdout ? " (holdout)" : ""}: ${pct(q.ret)}, ${q.pnl >= 0 ? "+" : ""}${q.pnl.toFixed(0)} USDT`}</title>
            <rect x={x - 2} y={padT} width={bw + 4} height={H - padT - padB} fill="transparent" />
            <rect x={x} y={top} width={bw} height={h} rx={Math.min(4, bw / 2)} fill={fill} />
            {q.holdout && <rect x={x} y={top} width={bw} height={h} rx={Math.min(4, bw / 2)} fill={`url(#${hatch})`} />}
            {(qs.length <= 12 || i % 2 === 0) && (
              <text x={x + bw / 2} y={H - 6} textAnchor="middle" fontSize="10" fill={theme.textSecondary}>
                {quarterName(q.start_ts).replace("20", "’").replace(" ", "")}
              </text>
            )}
          </g>
        );
      })}
    </svg>
  );
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** Return of each calendar month over all years (all Januaries together, ...). */
function SeasonBars({ seasons, symbol, theme }: { seasons: Season[]; symbol: string; theme: Theme }) {
  const W = 640, H = 150, padL = 44, padB = 22, padT = 8;
  const maxAbs = Math.max(0.01, ...seasons.map((m) => Math.abs(m.ret)));
  const y = (v: number) => padT + ((maxAbs - v) / (2 * maxAbs)) * (H - padT - padB);
  const slot = (W - padL) / 12;
  const bw = Math.min(36, slot - 6);
  const ticks = [maxAbs, 0, -maxAbs];
  return (
    <svg viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label={`${symbol} return by calendar month`} style={{ maxWidth: W }}>
      {ticks.map((t) => (
        <g key={t}>
          <line x1={padL} x2={W} y1={y(t)} y2={y(t)} stroke={t === 0 ? theme.textSecondary : theme.grid} strokeWidth={1} />
          <text x={padL - 6} y={y(t) + 4} textAnchor="end" fontSize="10" fill={theme.textSecondary}>
            {pct(t, 0)}
          </text>
        </g>
      ))}
      {seasons.map((m, i) => {
        const x = padL + i * slot + (slot - bw) / 2;
        const top = Math.min(y(m.ret), y(0));
        const h = Math.max(1, Math.abs(y(m.ret) - y(0)));
        return (
          <g key={m.month}>
            <title>{`${MONTHS[m.month - 1]} over ${m.years} year${m.years === 1 ? "" : "s"}: ${pct(m.ret)}, ${m.pnl >= 0 ? "+" : ""}${m.pnl.toFixed(0)} USDT`}</title>
            <rect x={x - 3} y={padT} width={bw + 6} height={H - padT - padB} fill="transparent" />
            {m.years > 0 && <rect x={x} y={top} width={bw} height={h} rx={Math.min(4, bw / 2)} fill={m.ret >= 0 ? theme.blue : theme.red} />}
            <text x={x + bw / 2} y={H - 6} textAnchor="middle" fontSize="10" fill={theme.textSecondary}>
              {MONTHS[m.month - 1]}
            </text>
          </g>
        );
      })}
    </svg>
  );
}

function checkValue(card: Scorecard, name: string): number | null {
  const c = card.checks.find((x) => x.name === name);
  return typeof c?.value === "number" ? c.value : null;
}

function ScorecardCard({ card, own }: { card: Scorecard; own: boolean }) {
  const theme = useTheme();
  const s = card.stats;
  return (
    <section className="card stack">
      <div className="row">
        <h2 style={{ margin: 0 }}>{card.symbol}</h2>
        {own && <span className="badge">own symbol</span>}
        <Pass ok={card.passed} />
        <span className="muted">
          profitable quarters {s.profitable_periods === null ? "–" : `${Math.round((s.profitable_periods ?? 0) * 100)}%`} · top quarter share{" "}
          {s.top_period_share === null ? "– (no total profit)" : `${Math.round((s.top_period_share ?? 0) * 100)}%`} · worst {pct(s.worst_period)}
        </span>
      </div>
      <QuarterBars card={card} theme={theme} />
      <div className="legend muted">
        <span><i className="sw" style={{ background: theme.blue }} /> gain</span>
        <span><i className="sw" style={{ background: theme.red }} /> loss</span>
        <span><i className="sw sw-hatch" style={{ background: theme.textSecondary }} /> holdout (never used for tuning)</span>
      </div>
      {card.seasons && card.seasons.length > 0 && (
        <>
          <div className="row">
            <b>Seasonality</b>
            <span className="muted">
              each calendar month over all years · best month brings{" "}
              {checkValue(card, "top calendar month share") === null ? "– (no total profit)" : `${Math.round((checkValue(card, "top calendar month share") ?? 0) * 100)}%`} of the profit ·{" "}
              {checkValue(card, "profitable calendar months") === null ? "–" : `${Math.round((checkValue(card, "profitable calendar months") ?? 0) * 12)}/12`} months profitable
            </span>
          </div>
          <SeasonBars seasons={card.seasons} symbol={card.symbol} theme={theme} />
        </>
      )}
      <table>
        <thead>
          <tr>
            <Th label="Market type" />
            <Th num label="Days" />
            <Th num label="Return" />
            <th>Result</th>
          </tr>
        </thead>
        <tbody>
          {card.market_types.map((m) => (
            <tr key={m.label}>
              <td>{m.label}</td>
              <td className="num">{m.days}</td>
              <td className="num">{pct(m.ret)}</td>
              <td>{m.judged ? <Pass ok={!!m.passed} /> : <span className="muted">too few days to judge</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <details>
        <summary className="muted">Quarters as a table</summary>
        <table>
          <tbody>
            {card.quarters.map((q) => (
              <tr key={q.start_ts}>
                <td>
                  {quarterName(q.start_ts)}
                  {q.holdout ? " (holdout)" : ""}
                </td>
                <td className="num">{pct(q.ret)}</td>
                <td className="num">{q.pnl.toFixed(0)} USDT</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </section>
  );
}

export function ConsistencyPanel({ report, symbol }: { report: RobustnessReport; symbol: string }) {
  const profitableNeighbours = report.neighbours.filter((n) => (n.total_return ?? 0) > 0).length;
  return (
    <div className="stack">
      <div className="row">
        <Pass ok={report.passed} />
        <span className="muted">checked {fmtTs(report.created_ts)} · consistent on {report.passing_symbols.join(", ") || "no symbol"}</span>
      </div>
      <div className="tiles">
        <div className="tile">
          <div className="tile-label">Deflated Sharpe</div>
          <TileHelp label="Deflated Sharpe" />
          <div className="tile-value">{report.deflated_sharpe === null ? "–" : report.deflated_sharpe.toFixed(2)}</div>
          <div className="muted">over {report.trials} trial{report.trials === 1 ? "" : "s"}</div>
        </div>
        <div className="tile">
          <div className="tile-label">Neighbours profitable</div>
          <TileHelp label="Neighbours profitable" />
          <div className="tile-value">
            {profitableNeighbours}/{report.neighbours.length}
          </div>
          <div className="muted">one step away</div>
        </div>
        <div className="tile">
          <div className="tile-label">Monte Carlo drawdown</div>
          <TileHelp label="Monte Carlo drawdown" />
          <div className="tile-value">{(report.mc_drawdown_p95 * 100).toFixed(1)}%</div>
          <div className="muted">95th pct · median {(report.mc_drawdown_median * 100).toFixed(1)}%</div>
        </div>
      </div>
      <div className="grid2">
        {Object.values(report.scorecards).map((c) => (
          <ScorecardCard key={c.symbol} card={c} own={c.symbol === symbol} />
        ))}
      </div>
      <Glossary terms={["Market type", "Days"]} />
      <section className="card">
        <h2>Checks</h2>
        <table>
          <tbody>
            {report.checks.map((c) => (
              <tr key={c.name}>
                <td>
                  <Pass ok={c.passed} />
                </td>
                <td className="check-cell">
                  <CheckName name={c.name} detail={c.detail} />
                </td>
                <td className="num">{typeof c.value === "number" ? (Number.isInteger(c.value) ? c.value : c.value.toFixed(3)) : c.value === null || c.value === undefined ? "–" : String(c.value)}</td>
                <td className="muted">{String(c.threshold ?? "")}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
      {report.neighbours.length > 0 && (
        <details className="card">
          <summary>Neighbouring parameter sets</summary>
          <table>
            <tbody>
              {report.neighbours.map((n) => (
                <tr key={n.changed}>
                  <td className="mono">{n.changed}</td>
                  <td className="num">{pct(n.total_return)}</td>
                  <td className="num">{n.objective === null ? "–" : n.objective.toFixed(4)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      )}
    </div>
  );
}
