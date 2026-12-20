// One word per concept, everywhere on screen. Each term has a plain label and, where the term is worth explaining, a one-line hint.
// Pages import from here instead of writing the words again. Banned words (jargon) never appear in a label or hint: see tests/glossary.test.js.

export const TERMS = {
  compared: { label: 'Compared with', hint: 'What a result is measured against, for example the S&P 500.' },
  aheadBehind: { label: 'Ahead or behind', hint: 'How far in front of, or behind, what it is compared with, in percentage points.' },
  didBetter: { label: 'Did better', hint: 'Finished ahead of what it is compared with.' },
  nothingToCompare: { label: 'Nothing to compare yet' },
  comparisonNext: { label: 'Comparison starts at the next close' },
  eachAgainstCompared: { label: 'Each strategy against what it is compared with' },
  analyst: { label: 'The analyst', hint: 'The AI that reads the news a few times a day and writes the ideas for Hunting.' },
  ideasFinished: { label: 'ideas finished' },
  byConfidence: { label: 'By confidence', hint: 'How sure the analyst said it was when it wrote the idea.' },
  confidence: { label: 'confidence' },
  worstDrop: { label: 'Worst drop', hint: 'The biggest fall from a high point during the month.' },
  dropFromPeak: { label: 'Drop from peak', hint: 'How far the value is below its highest point so far.' },
  rebalance: { label: 'Rebalance', hint: 'The monthly check where Hold sells what dropped out and buys what moved in.' },
  quality: { label: 'Quality', hint: 'Profit earned on the owners’ money, from company filings.' },
  trend12: { label: '12-month trend', hint: 'The price change over the last 12 months, ignoring the latest month.' },
  paper: { label: 'Paper account', hint: 'Practice money. The bot is not using real money.' },
  sign: { label: 'The sign', hint: 'What has to happen before the bot buys.' },
  waitsForSign: { label: 'Waits for a sign' },
  waitingForSign: { label: 'Waiting for a sign' },
  utBot: { label: 'Trend rule', hint: 'A trend rule: up means the price is above its trailing stop line.' },
  rightNow: { label: 'Right now', hint: 'An estimate from current prices. Official figures do not change until the market closes.' },
  estimate: { label: 'estimate', hint: 'Worked out from current prices. It is not an official figure and is never saved.' },
  atLastClose: { label: 'At the last close', hint: 'Official figures change once a day, after the market closes. ‘Right now’ is an estimate from current prices.' },
  gettingPrices: { label: 'getting prices…' },
  pts: { label: 'pts', hint: 'Percentage points: the gap between two percentages.' },
}

export const label = (k) => TERMS[k]?.label ?? ''
export const hint = (k) => TERMS[k]?.hint ?? ''

/** What each strategy is compared with (the name of the thing itself). */
export const COMPARED_WITH = { hold: 'the halal list', hunt: 'the S&P 500', crypto: 'holding Bitcoin' }
export const comparedWith = (strategy) => COMPARED_WITH[strategy] ?? 'its comparison'

/** Words a non-specialist would not know. They never appear on screen; the test checks every label and hint above for them. */
export const BANNED = [
  'thesis', 'theses', 'sleeve', 'judge', 'trigger', 'benchmark', 'universe', 'conviction', 'drawdown', 'momentum', 'ROE', 'exposure',
  'notional', 'bps', 'intent', 'reconcile', 'reconciliation', 'ledger', 'PnL', 'flip', 'regime', 'payload',
]
export const bannedIn = (text) => BANNED.filter((w) => new RegExp(`\\b${w}\\b`, 'i').test(String(text ?? '')))
