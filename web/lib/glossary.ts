/**
 * Plain-language descriptions of every number the dashboard shows. One place, so
 * tiles, table headers and gate checks all explain a metric the same way.
 */

export const METRIC_HELP: Record<string, string> = {
  total_return: "Profit or loss over the whole period, as a share of the starting capital, after fees and funding.",
  cagr: "Compound annual growth rate: the yearly return that would give the same result. Lets you compare periods of different length.",
  max_drawdown: "The largest fall from a peak in equity to the low that followed. How much you would have been down at the worst moment. Lower is better.",
  sharpe: "Return per unit of risk (annual average return ÷ volatility). Above 1 is good, above 2 is very good, below 0 means it lost money.",
  sortino: "Like Sharpe, but only counts downside volatility, so big winning days are not punished. Higher is better.",
  calmar: "Yearly return ÷ max drawdown. How much you earn for the worst pain you sit through. Above 1 is good.",
  trades: "Number of round trips (open, then close). Too few trades means the result could be luck.",
  win_rate: "Share of trades that made money. A low win rate is fine if the winners are much bigger than the losers.",
  profit_factor: "Money won by winning trades ÷ money lost by losing trades. Above 1 is profitable; 1.2 or more is the bar for G1.",
  avg_trade: "Average net profit or loss per trade, in USDT, after fees and funding.",
  total_fees: "Trading fees paid to the exchange, in USDT. On short timeframes this is often what turns a good signal into a loss.",
  total_funding: "Funding payments of perpetual futures, in USDT. Positive means received, negative means paid.",
  exposure: "Share of the time a position was open. 20% means the strategy was in the market one bar in five.",
  final_equity: "Account value at the end: starting capital plus all profit and loss.",
  buy_hold_return: "What simply buying at the start and holding to the end would have returned. A benchmark to beat.",
  years: "Length of the tested period in years.",
};

/** Other labels that appear in tiles and table headers. */
export const TERM_HELP: Record<string, string> = {
  "Max DD": METRIC_HELP.max_drawdown,
  PF: METRIC_HELP.profit_factor,
  Return: METRIC_HELP.total_return,
  CAGR: METRIC_HELP.cagr,
  Sharpe: METRIC_HELP.sharpe,
  "Win rate": METRIC_HELP.win_rate,
  Trades: METRIC_HELP.trades,
  "In-sample Sharpe": "Sharpe of the best parameters on the data they were tuned on. Always flattering.",
  "IS Sharpe": "In-sample Sharpe: on the training window the parameters were tuned on. Always flattering.",
  "Out-of-sample Sharpe": "Sharpe on test windows the tuning never saw, stitched together. This is the honest number.",
  "OOS Sharpe": "Out-of-sample Sharpe: on the next window, which the tuning never saw. The honest number.",
  "OOS / IS": "Out-of-sample Sharpe ÷ in-sample Sharpe. Near 1 means the edge survives on new data; near 0 or negative means it was fitted to noise. G2 needs ≥ 0.5.",
  "OOS return": "Return on the unseen test windows only.",
  "OOS trades": "Trades on the unseen test window.",
  "Deflated Sharpe": "Probability that the Sharpe ratio is real skill and not the luck of trying many parameter sets (all trials on this strategy, symbol and timeframe are counted). G2 needs ≥ 0.90.",
  "Neighbours profitable": "Parameter sets one step away from the chosen one (each parameter nudged up or down). If most of them also make money, the result is not a lucky spike. G2 needs ≥ 70%.",
  "Monte Carlo drawdown": "The trades are reshuffled 1000 times. The 95th percentile drawdown is how deep the drawdown gets in a bad-luck ordering. G2 needs ≤ 35%.",
  "Equity (virtual)": "Value of this deployment's virtual paper account: capital plus realised and unrealised profit.",
  "P&L": "Profit or loss since the deployment started, in USDT.",
  Position: "Current position: long (bet on a rise), short (bet on a fall) or flat, and its size in coins.",
  Entry: "Average price the open position was entered at.",
  "Stop-loss": "Price at which the exchange closes the position automatically to cap the loss.",
  "Fees / funding": "Trading fees paid / funding received (+) or paid (−), in USDT.",
  "Market type": "Days are labelled by the trailing 30-day price change: up (more than +10%), down (less than −10%) or sideways (in between).",
  Days: "How many days of this market type the history contains. Types with fewer than 30 days are not judged.",
  Gross: "Profit or loss of the trade before fees and funding.",
  Fees: METRIC_HELP.total_fees,
  Funding: METRIC_HELP.total_funding,
  "Net P&L": "Profit or loss of the trade after fees and funding.",
  Bars: "How many candles the trade was held.",
  "Exit reason": "Why the trade closed: order (the strategy decided), stop_loss, take_profit, liquidation, or end (the test ended while it was open).",
};

const CHECK_HELP: Record<string, string> = {
  trades: "Enough trades that the result is not luck.",
  "years of data": "Tested on enough history to include different market conditions.",
  "total return": "Made money on the tuning period.",
  "profit factor": "Winners earned clearly more than losers lost.",
  "max drawdown": "The worst fall from a peak stayed within the limit.",
  "walk-forward OOS/IS Sharpe": "Out-of-sample Sharpe is at least half the in-sample Sharpe: the edge survives on data the tuning never saw.",
  "holdout return": "Profitable on the most recent 20% of data, kept aside and used only here.",
  "return with fees": "Still profitable with trading fees multiplied, so it does not depend on a thin margin.",
  "profitable symbols": "The same parameters make money on several coins, not just the one they were tuned on.",
  "profitable quarters": "Share of calendar quarters that made money. Needs ≥ 60%: steady, not one good season.",
  "top quarter share": "The best quarter's share of the total profit. Needs ≤ 30%: profit must not come from one lucky quarter. Fails when the total is a loss.",
  "worst quarter": "Return of the worst calendar quarter. Needs ≥ −10%.",
  "market type": "Return over all days of this market type (up, down or sideways). Must not lose more than 2% in any type.",
  "top calendar month share": "Profit is added up per calendar month over all years (all Januaries, all Februaries, ...). The best month's share of the total must be ≤ 25%; an even spread is about 8%. A high share means the strategy only works in one season. Fails when the total is a loss.",
  "profitable calendar months": "Share of the 12 calendar months (summed over all years) that made money. Needs ≥ 50%.",
  "consistent symbols": "Symbols that pass every consistency check above, the strategy's own symbol included.",
  "deflated Sharpe": TERM_HELP["Deflated Sharpe"],
  "neighbours profitable": TERM_HELP["Neighbours profitable"],
  "neighbour objective ratio": "Median score of the neighbouring parameter sets ÷ the chosen set's score. Needs ≥ 0.5: nearby settings work almost as well.",
  "Monte Carlo drawdown p95": TERM_HELP["Monte Carlo drawdown"],
  "live trading": "Moving to live trading is the owner's decision and is disabled in this version.",
};

/** Description of a gate check by its name ("BTCUSDT worst quarter" → "worst quarter"). */
export function checkHelp(name: string): string | undefined {
  const n = name.replace(/^[A-Z0-9]+USDT /, "");
  if (CHECK_HELP[n]) return CHECK_HELP[n];
  if (n.startsWith("market type")) return CHECK_HELP["market type"];
  if (n.startsWith("return with fees")) return CHECK_HELP["return with fees"];
  return undefined;
}

export function termHelp(label: string): string | undefined {
  return TERM_HELP[label];
}
