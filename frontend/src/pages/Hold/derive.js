// Hold page derivations. Pure, null-safe, API-shaped input only (never reshape the source; a missing number stays null).
import { finiteNumber } from '../../utils/format.js'
import { SECTOR_ORDER, plainWords, rebalanceAt, rebalanceWhen, sectorOf } from '../../data/derive.js'
import { dayMonth, localDate, shares } from '../../utils/figures.js'

export { rebalanceAt, rebalanceWhen, shares }
const NEW_YORK = 'America/New_York'

/** The two selection rules from settings (`hold.holdings`, `hold.keep_rank`), plus the pause limits. Falls back to the config defaults 25 / 40. */
export function rulesOf(cfg) {
  const buy = finiteNumber(cfg?.holdings), keep = finiteNumber(cfg?.keep_rank)
  return {
    buy: buy > 0 ? buy : 25,
    keep: keep > 0 ? keep : 40,
    dropLimit: finiteNumber(cfg?.drawdown_pause_pct),
    known: cfg != null,
  }
}

/** 'buy' (top N, bought) | 'keep' (kept while held) | 'out' | 'none' (no rank). */
export function zoneOf(rank, rules) {
  const r = finiteNumber(rank)
  if (r == null) return 'none'
  return r <= rules.buy ? 'buy' : r <= rules.keep ? 'keep' : 'out'
}

const FLAG_LABEL = { no_roe: 'No quality data', no_momentum: 'No 12-month trend' }
export const flagLabel = (f) => FLAG_LABEL[f] ?? String(f).replace(/_/g, ' ')

const REASON_LABEL = { manual: 'Manual', drawdown: 'Drop limit', underperformance: 'Behind what it is compared with' }
export const reasonLabel = (r) => (r ? REASON_LABEL[r] ?? String(r).replace(/_/g, ' ') : null)

/** ROE and momentum arrive as fractions; the page shows % units. */
export const asPct = (fraction) => {
  const n = finiteNumber(fraction)
  return n == null ? null : n * 100
}

/** Dollars gained since start, from the value and the return since start (value minus the funded budget). */
export function gainSinceStart(value, returnPct) {
  const v = finiteNumber(value), r = finiteNumber(returnPct)
  if (v == null || r == null || r <= -100) return null
  return v - v / (1 + r / 100)
}

/**
 * Hold points (daily, or the time-stamped intraday points of `useValueSeries`) -> chart rows: Hold and benchmark indexed to 100
 * at the first point both exist, drop from peak (%), Hold minus benchmark (pts). The intraday series has no benchmark: Hold is then
 * indexed at its first value (the launch) and the benchmark and the difference stay null (no line is drawn, none is invented).
 * Time-stamped points keep `time` and `at`, which ProChart uses as the x.
 */
export function holdRows(points) {
  if (!Array.isArray(points) || !points.length) return []
  const both = points.find((p) => finiteNumber(p.value) > 0 && finiteNumber(p.benchmark_index) > 0)
  const first = both ?? points.find((p) => finiteNumber(p.value) > 0)
  if (!first) return []
  const v0 = finiteNumber(first.value), b0 = both ? finiteNumber(both.benchmark_index) : null
  let peak = -Infinity
  return points.map((p) => {
    const v = finiteNumber(p.value), b = finiteNumber(p.benchmark_index)
    if (v != null) peak = Math.max(peak, v)
    const hold = v == null ? null : (v / v0) * 100
    const bench = b == null || b0 == null ? null : (b / b0) * 100
    const row = {
      date: p.date, isIndexBase: p === first, value: v, hold, bench,
      drawdown: v == null ? null : (v / peak - 1) * 100,
      spread: hold == null || bench == null ? null : hold - bench,
    }
    if (typeof p.time === 'number') { row.time = p.time; row.at = p.at }
    return row
  })
}
export function holdRowsKey(rows) {
  if (!rows?.length) return 'empty'
  return JSON.stringify(rows.map((r) => [r.time, r.at, r.date, r.isIndexBase, r.value, r.hold, r.bench, r.drawdown, r.spread]))
}

/**
 * The span a scale should cover so a few extreme values do not flatten the rest (real momentum reaches +600% while most stocks
 * sit between -50% and +100%). Values inside Tukey's fences (1.5 x the interquartile range) set [lo, hi]; the scale is `broken`
 * only when the values beyond them would leave the bulk less than 40% of the scale (a span 2.5 times wider: a skewed list such as
 * return on equity up to 127% stays whole). Callers draw the values outside [lo, hi] pinned at the edge with their number printed,
 * so nothing is hidden. Null when there is no value.
 */
export function robustSpan(values) {
  const v = (values ?? []).map(finiteNumber).filter((n) => n != null).sort((a, b) => a - b)
  if (!v.length) return null
  const full = { lo: v[0], hi: v.at(-1), broken: false }
  if (v.length < 8) return full
  const q = (p) => { const i = (v.length - 1) * p, a = Math.floor(i), b = Math.ceil(i); return v[a] + (v[b] - v[a]) * (i - a) }
  const q1 = q(0.25), q3 = q(0.75), iqr = q3 - q1
  const inside = v.filter((n) => n >= q1 - 1.5 * iqr && n <= q3 + 1.5 * iqr)
  if (!inside.length) return full
  const lo = inside[0], hi = inside.at(-1)
  return hi > lo && full.hi - full.lo > 2.5 * (hi - lo) ? { lo, hi, broken: true } : full
}

// The shared sector lookup (data/derive.js), so a stock sits in the same group on the Hold and Overview maps.
export const HOLD_SECTOR_ORDER = SECTOR_ORDER
export const holdSectorOf = sectorOf

/** The day a rebalance moment falls on in New York (the API's rebalance dates are New York dates). */
export const nyDate = (d) => localDate(d, NEW_YORK)

/** Benchmark in dollars for the horizon: the first value scaled by the benchmark index. null when unknown. */
export function benchDollars(points) {
  const first = (points ?? []).find((p) => finiteNumber(p.value) > 0 && finiteNumber(p.benchmark_index) > 0)
  return (points ?? []).map((p) => {
    const b = finiteNumber(p.benchmark_index)
    return first && b != null ? (finiteNumber(first.value) * b) / finiteNumber(first.benchmark_index) : null
  })
}

/** quantity x price of one fill, or null. */
export function notional(f) {
  const q = finiteNumber(f?.quantity), p = finiteNumber(f?.price)
  return q == null || p == null ? null : q * p
}
/** Sum of fill notionals; null when any fill lacks a quantity or price (never a partial sum shown as the total). */
export function fillsTotal(fills) {
  if (!Array.isArray(fills)) return null
  let sum = 0
  for (const f of fills) {
    const n = notional(f)
    if (n == null) return null
    sum += n
  }
  return sum
}

/** Earlier monthly rebalances from the activity feed (newest first), as { at, text }. */
export function rebalanceHistory(activity) {
  return (activity ?? [])
    .filter((a) => a?.sleeve === 'hold' && a?.kind === 'rebalance' && a.at)
    .map((a) => ({ at: new Date(a.at), text: plainWords(String(a.text ?? '').replace(/^Monthly rebalance:\s*/i, '').replace(/\.$/, '')) }))
    .filter((r) => Number.isFinite(r.at.getTime()))
}

/** A Date from an API timestamp, or null when it is missing or unreadable. */
export function dateOrNull(v) {
  if (!v) return null
  const d = new Date(v)
  return Number.isFinite(d.getTime()) ? d : null
}

const WD = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']
/** '2026-12-01' -> 'Tue 1 Dec' */
export function weekdayDate(iso) {
  if (!iso) return '–'
  const d = new Date(String(iso).length === 10 ? `${iso}T12:00:00Z` : iso)
  if (!Number.isFinite(d.getTime())) return '–'
  return `${WD[d.getUTCDay()]} ${dayMonth(d)}`
}

/** Median of the finite numbers in a list, or null. */
export function median(list) {
  const v = (list ?? []).map(finiteNumber).filter((n) => n != null).sort((a, b) => a - b)
  if (!v.length) return null
  const m = Math.floor(v.length / 2)
  return v.length % 2 ? v[m] : (v[m - 1] + v[m]) / 2
}

/** Convex hull (monotone chain) of [x, y] pairs; returns the hull in order. */
export function hull(points) {
  const p = [...points].sort((a, b) => a[0] - b[0] || a[1] - b[1])
  if (p.length < 3) return p
  const cross = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
  const lower = [], upper = []
  for (const q of p) { while (lower.length >= 2 && cross(lower.at(-2), lower.at(-1), q) <= 0) lower.pop(); lower.push(q) }
  for (const q of [...p].reverse()) { while (upper.length >= 2 && cross(upper.at(-2), upper.at(-1), q) <= 0) upper.pop(); upper.push(q) }
  return [...lower.slice(0, -1), ...upper.slice(0, -1)]
}

/** Ranking sorted by rank (unranked last, then by symbol). */
export function byRank(a, b) {
  const x = finiteNumber(a?.rank), y = finiteNumber(b?.rank)
  if (x == null && y == null) return String(a?.symbol).localeCompare(String(b?.symbol))
  if (x == null) return 1
  if (y == null) return -1
  return x - y
}
