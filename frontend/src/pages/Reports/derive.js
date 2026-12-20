// Reports page: pure derivations from the API shapes (GET /api/v2/reports and GET /api/missed-opportunities).
// Weekly report fields are FRACTIONS (ret_5d 0.142 = 14.2%, hit_rate 0.5 = 50%, mean_excess -0.0075 = -0.75 pts, closed return 0.12 = 12%);
// monthly fields ending _pct are already percentage points. Nothing here turns a missing number into 0.
import { finiteNumber } from '../../utils/format.js'
import { minus, plainWords, reasonOf, REASONS } from '../../data/derive.js'
import { isOwned } from './movers.js'
import { strategyState } from '../../data/strategies.js'

export { reasonOf, REASONS, strategyState }
import { dayMonth } from '../../utils/figures.js'

export const STRATS = ['hold', 'hunt', 'crypto']
const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
const MONTH_LONG = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December']

/** fraction -> percentage points (0.142 -> 14.2); null stays null */
export const fromFraction = (v) => { const n = finiteNumber(v); return n == null ? null : n * 100 }

/* ---------------- Why a big move was not held: one short label and one colour each ---------------- */
export const MISS_ORDER = ['unseen', 'seen', 'waiting', 'rejected', 'other']

/**
 * One row per big move. outcome: 'caught' (rose and held), 'missed' (rose, not held), 'avoided' (fell, not held),
 * 'heldFall' (fell and held), or null when the move is unknown or exactly flat.
 */
export function moveRows(report) {
  const list = Array.isArray(report?.missed_opportunities) ? report.missed_opportunities : []
  return list.map((m, i) => {
    const move = fromFraction(m.ret_5d)
    const hunt = m.held_hunt === true
    const hold = m.held_hold === true
    const reason = reasonOf(m.why_not)
    const held = hunt || hold || reason.key === 'held'
    const dir = move == null || move === 0 ? null : move > 0 ? 'up' : 'down'
    const outcome = dir === 'up' ? (held ? 'caught' : 'missed') : dir === 'down' ? (held ? 'heldFall' : 'avoided') : null
    return { key: `${m.symbol ?? 'row'}-${i}`, rank: i + 1, symbol: m.symbol ?? '–', move, dir, idea: m.had_thesis === true, hunt, hold, held, reason, outcome }
  })
}

/** Caught against missed (rises), avoided against held (falls), and why the missed rises were missed. */
export function tallyOf(rows) {
  const t = { total: rows.length, rises: 0, falls: 0, caught: 0, missed: 0, avoided: 0, heldFall: 0, why: {} }
  for (const r of rows) {
    if (r.dir === 'up') t.rises++
    if (r.dir === 'down') t.falls++
    if (r.outcome) t[r.outcome]++
    if (r.outcome === 'missed') t.why[r.reason.key] = (t.why[r.reason.key] ?? 0) + 1
  }
  return t
}

/** Rows that pass the table filter: all | missed | caught | falls | reason:<key> (a reason among the missed rises). */
export function filterRows(rows, filter) {
  if (filter === 'missed') return rows.filter((r) => r.dir === 'up' && !isOwned(r))
  if (filter === 'caught') return rows.filter(isOwned)
  if (filter === 'falls') return rows.filter((r) => r.dir === 'down' && !isOwned(r))
  if (filter?.startsWith('reason:')) { const k = filter.slice(7); return rows.filter((r) => r.dir === 'up' && !isOwned(r) && r.reason.key === k) }
  return rows
}

/** Largest absolute move, rounded up to a whole percent: the shared scale of every bar in the table. */
export function moveScale(rows) {
  const m = Math.max(0, ...rows.map((r) => Math.abs(r.move ?? 0)))
  return m > 0 ? Math.ceil(m) : 1
}

/* ---------------- Weeks ---------------- */
const isoDay = (s) => (typeof s === 'string' && /^\d{4}-\d{2}-\d{2}/.test(s) ? s.slice(0, 10) : null)
/** '2026-11-16'..'2026-11-20' -> "16–20 Nov"; across months "30 Nov – 4 Dec". */
export function weekLabel(w) {
  const a = isoDay(w?.week_start), b = isoDay(w?.week_end)
  if (!a && !b) return '–'
  if (!a || !b) return dayMonth(a ?? b)
  const [, am] = a.split('-'), [, bm] = b.split('-')
  if (am === bm) return `${Number(a.slice(8))}–${dayMonth(b)}`
  return `${dayMonth(a)} – ${dayMonth(b)}`
}
/** A short label for the picker: "16 Nov" (the Monday). */
export const weekShort = (w) => (isoDay(w?.week_start) ? dayMonth(isoDay(w.week_start)) : weekLabel(w))
export const weekKey = (w) => `${isoDay(w?.week_end) ?? '?'}|${isoDay(w?.week_start) ?? '?'}`

/**
 * Every stored weekly report, newest first. `latest` (GET /api/missed-opportunities) is the newest report; it is added
 * only when the reports list does not already contain that week (they are the same stored payloads).
 */
export function mergeWeeks(weekly, latest) {
  const list = (Array.isArray(weekly) ? weekly : []).filter((w) => w && typeof w === 'object')
  if (latest && typeof latest === 'object' && Array.isArray(latest.missed_opportunities) && !list.some((w) => weekKey(w) === weekKey(latest))) list.push(latest)
  return [...list].sort((x, y) => String(isoDay(y.week_end) ?? '').localeCompare(String(isoDay(x.week_end) ?? '')))
}

/** Track record, percent units: hitRate 50 (level), meanExcess -0.75 (pts). */
export function trackOf(report) {
  const t = report?.track_record ?? {}
  const one = (x) => ({ count: finiteNumber(x?.count), hitRate: fromFraction(x?.hit_rate), meanExcess: fromFraction(x?.mean_excess) })
  return { ...one(t), by: ['high', 'medium', 'low'].map((k) => ({ key: k, ...one(t.by_conviction?.[k]) })) }
}

/** Judge spend for the week, and the spend per run (null when there were no runs). */
export function spendOf(report) {
  const usd = finiteNumber(report?.judge_spend_usd)
  const runs = finiteNumber(report?.judge_runs)
  return { usd, runs, perRun: usd != null && runs ? usd / runs : null }
}

/* ---------------- Months ---------------- */
/** The dates of the recorded daily closes (GET /api/v2/history points with a total), oldest first. */
export function closeDates(points) {
  return (Array.isArray(points) ? points : []).filter((p) => finiteNumber(p?.total) != null && isoDay(p?.date)).map((p) => isoDay(p.date)).sort()
}
/**
 * Where a month's results are measured from (API: the last recorded close before the month, or the month's first close when
 * there is none): { date, inMonth } or null when no close is known. On a young bot that is the first close, so a month with one
 * close reads 0.00% by definition; the page says which close it counts from.
 */
export function baselineOf(monthKey, closes) {
  if (!monthKey || !Array.isArray(closes)) return null
  const before = closes.filter((d) => d < `${monthKey}-01`).at(-1)
  if (before) return { date: before, inMonth: false }
  const first = closes.find((d) => d.startsWith(monthKey))
  return first ? { date: first, inMonth: true } : null
}
/** Number of days in 'YYYY-MM'. */
export function daysIn(monthKey) {
  const [y, m] = String(monthKey).split('-').map(Number)
  return Number.isFinite(y) && Number.isFinite(m) ? new Date(Date.UTC(y, m, 0)).getUTCDate() : 30
}
/** 'YYYY-MM' -> the month as the page names it ({ key, long, mon, year }), for a month with no results yet. */
export function monthName(monthKey) {
  if (!/^\d{4}-\d{2}$/.test(String(monthKey))) return null
  const mi = Number(monthKey.slice(5)) - 1
  return { key: monthKey, long: `${MONTH_LONG[mi]} ${monthKey.slice(0, 4)}`, mon: MON[mi], year: monthKey.slice(0, 4) }
}
/** API monthly rows (newest first, one per strategy) -> months oldest first, each with a result per strategy. */
export function monthsOf(monthly) {
  const by = new Map()
  for (const m of Array.isArray(monthly) ? monthly : []) {
    const key = typeof m?.month === 'string' && /^\d{4}-\d{2}$/.test(m.month) ? m.month : null
    if (!key || !STRATS.includes(m.sleeve)) continue
    if (!by.has(key)) by.set(key, {})
    const ret = finiteNumber(m.return_pct), bench = finiteNumber(m.benchmark_return_pct)
    const from = fromOf(m.from), benchFrom = isoDay(m.benchmark_from)
    const rel = from != null && from === benchFrom ? minus(ret, bench) : null
    by.get(key)[m.sleeve] = { ret, bench, rel, drop: finiteNumber(m.max_drawdown_pct), from, benchFrom }
  }
  const keys = [...by.keys()].sort()
  const years = new Set(keys.map((k) => k.slice(0, 4)))
  return keys.map((key) => {
    const y = key.slice(0, 4), mi = Number(key.slice(5)) - 1
    const r = by.get(key)
    const beat = STRATS.filter((s) => r[s]?.rel != null && r[s].rel > 0).length
    const known = STRATS.filter((s) => r[s]?.rel != null).length
    // where the month counts from, when every strategy's row says the same: 'budget' (the first month: the starting money) or a close date
    const froms = [...new Set(STRATS.filter((s) => r[s]).map((s) => r[s].from))]
    const from = froms.length === 1 ? froms[0] : null
    return { key, short: years.size > 1 ? `${MON[mi]} ’${y.slice(2)}` : MON[mi], long: `${MONTH_LONG[mi]} ${y}`, mon: MON[mi], year: y, rows: r, beat, known, from }
  })
}
/** The API's `from`: 'budget' (the month counts from the starting money), a close date 'YYYY-MM-DD', or null (not sent). */
const fromOf = (v) => (v === 'budget' ? 'budget' : isoDay(v))

/**
 * Where a month is counted from, for its heading and its day strip: { kind: 'budget' } (the first month counts from the starting
 * money: "from launch"), { kind: 'close', date, inMonth } (from that saved close), or null. The API's `from` decides; an API that
 * does not send it falls back to the closes (baselineOf).
 */
export function monthStart(month, closes) {
  if (month?.from === 'budget') return { kind: 'budget' }
  if (month?.from) return { kind: 'close', date: month.from, inMonth: month.from >= `${month.key}-01` }
  const base = baselineOf(month?.key, closes)
  return base ? { kind: 'close', ...base } : null
}
/** The heading's words for a month's start: 'Monthly results · from launch' or 'Monthly results · from the 25 Nov close'. */
export function monthKicker(start) {
  if (start?.kind === 'budget') return 'Monthly results · from launch'
  if (start?.kind === 'close') return `Monthly results · from the ${dayMonth(start.date)} close`
  return 'Monthly results'
}
