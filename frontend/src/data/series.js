// The value-over-time series every chart draws, from day one. Pure and null-safe; API-shaped input only.
//
// Two sources: the daily history (one saved close per day) and the intraday series (`GET /api/v2/intraday`: the launch point with
// the starting money, then every market bar; 5-minute bars for five days, then 15-minute, then hourly, over at most 30 days).
// A young bot has one or two daily closes, which draw nothing; the intraday series draws a real line from the first hour.
// Rule: the DAILY history is used once it has DAILY_MIN recorded days; before that the intraday series is used.
// Ten days is the point where a daily line reads as a shape, and it is well inside the intraday 30-day window, so switching
// never drops days that were on screen. Nothing is invented: intraday has no benchmark or Bitcoin index, so those stay null.
import { finiteNumber, parseDate } from '../utils/format.js'
import { DASH, dayMonth, localDate, money, pct, signedMoney, stamp, tone } from '../utils/figures.js'
import { MARKETS, localTime } from '../design/markets.js'

export const DAILY_MIN = 10
export const SERIES_KEYS = ['total', 'hold', 'hunt', 'crypto']
const NEW_YORK = 'America/New_York'
const NEW_YORK_MARKET = MARKETS.find((m) => m.id === 'nyc')

const valueOf = (key) => (key === 'total' ? (p) => p?.total : (p) => p?.value)
/** How many points of a key carry a value (recorded days, for daily points). */
export const recorded = (points, key = 'total') => (Array.isArray(points) ? points.filter((p) => finiteNumber(valueOf(key)(p)) != null).length : 0)

/** Daily points that carry a reading of a comparison index `key` (> 0): 'benchmark_index', 'btc_index' or 'benchmark_value'. */
export const readings = (points, key) => (Array.isArray(points) ? points.filter((p) => finiteNumber(p?.[key]) > 0).length : 0)
/** A comparison is measured from its second reading: the first is the 100 baseline, so with one reading a "0.00%" or "+3.0 pts"
    is a zero made by construction, not a measurement. Show "–" and say when it comes ('from next close', 'from next run'). */
export const comparisonKnown = (points, key) => readings(points, key) > 1

/**
 * Intraday payload -> points in the DAILY shape of the same key, plus the moment:
 *   'total'  -> { time, at, date, total, sleeves: { hold, hunt, crypto }, benchmark_value: null }   (like /api/v2/history points)
 *   strategy -> { time, at, date, value, benchmark_index: null, btc_index: null }                   (like /api/v2/sleeves/{name}/history points)
 * `time` is UTC seconds (the charts' x), `at` the API timestamp, `date` the viewer's local calendar date of that moment.
 * Sorted by time, one point per second (the later one wins). Unreadable timestamps are dropped; a missing value stays null.
 */
export function intradayPoints(intraday, key = 'total') {
  const list = Array.isArray(intraday?.points) ? intraday.points : []
  const byTime = new Map()
  for (const p of list) {
    const d = parseDate(p?.at)
    if (!d) continue
    const time = Math.floor(d.getTime() / 1000)
    const base = { time, at: p.at, date: localDate(d) }
    if (key === 'total') {
      const s = p.sleeves ?? {}
      byTime.set(time, { ...base, total: finiteNumber(p.total), sleeves: { hold: finiteNumber(s.hold), hunt: finiteNumber(s.hunt), crypto: finiteNumber(s.crypto) }, benchmark_value: null })
    } else {
      byTime.set(time, { ...base, value: finiteNumber(p.sleeves?.[key]), benchmark_index: null, btc_index: null })
    }
  }
  return [...byTime.values()].sort((a, b) => a.time - b.time)
}

/**
 * The series to draw for a value-over-time chart: `{ mode, points, resolution }`.
 *   key       'total' | 'hold' | 'hunt' | 'crypto'
 *   daily     the daily points of that key: `history.points` for 'total', `getSleeveHistory(key).points` for a strategy
 *             (undefined while they load)
 *   intraday  the `GET /api/v2/intraday` payload (null while it loads or when it failed)
 *   min       daily days needed before the daily history is used (DAILY_MIN)
 * mode: 'daily' (the daily points, unchanged) | 'intraday' (time-stamped points in the daily shape, see intradayPoints) | 'none'.
 * points always have the daily shape of the key, so the page's own row builders and hero lines take either.
 * With fewer than two drawable points the mode is 'none' and points are whatever exists (show the page's empty state).
 */
export function valueSeries({ key = 'total', daily, intraday, min = DAILY_MIN } = {}) {
  const days = Array.isArray(daily) ? daily : []
  if (recorded(days, key) >= min) return { mode: 'daily', points: days, resolution: '1Day' }
  const intra = intradayPoints(intraday, key)
  if (recorded(intra, key) >= 2 && recorded(intra, key) > recorded(days, key)) return { mode: 'intraday', points: endOnClose(intra, days, key), resolution: intraday?.resolution ?? null }
  return { mode: recorded(days, key) >= 2 ? 'daily' : 'none', points: days, resolution: days.length ? '1Day' : null }
}

/**
 * The intraday line ends on the saved close, as every headline does. The close of a New York day is saved a little after its last
 * regular bar (16:00 New York, or 13:00 on an early-close day), so that bar can differ from the close by a few dollars.
 * When the last bar is exactly that day's regular close, it takes the saved close's values; a strategy the close does not carry
 * keeps its bar value. An earlier delayed bar or a later bar keeps its own values.
 * Stock-market keys only ('total', 'hold', 'hunt'): Crypto's days are UTC days and its line is left as it is.
 */
function endOnClose(points, daily, key) {
  if (key === 'crypto' || points.length < 2) return points
  const get = valueOf(key)
  const close = [...daily].reverse().find((p) => finiteNumber(get(p)) != null)
  const last = points.at(-1)
  if (!close || typeof last?.time !== 'number') return points
  const ny = localTime(new Date(last.time * 1000), NEW_YORK)
  const closeMin = NEW_YORK_MARKET.sessions(ny.wd, ny.iso).find((s) => s[2] === 'open')?.[1]
  if (ny.iso !== close.date || closeMin == null || ny.h * 60 + ny.m !== closeMin || ny.s !== 0) return points
  let end
  if (key === 'total') {
    const keep = (k) => finiteNumber(close.sleeves?.[k]) ?? last.sleeves?.[k] ?? null
    end = { ...last, total: finiteNumber(close.total), sleeves: { hold: keep('hold'), hunt: keep('hunt'), crypto: keep('crypto') } }
  } else end = { ...last, value: finiteNumber(close.value) }
  return [...points.slice(0, -1), end]
}

/** Every plotted value participates in the identity; identical polls still give the same id. */
export function seriesId(series) {
  const pts = series?.points ?? []
  return JSON.stringify([series?.mode ?? 'none', series?.resolution ?? null, pts.map((p) => [
    p.time, p.at, p.date, finiteNumber(p.total), finiteNumber(p.value),
    finiteNumber(p.sleeves?.hold), finiteNumber(p.sleeves?.hunt), finiteNumber(p.sleeves?.crypto),
    finiteNumber(p.benchmark_value), finiteNumber(p.benchmark_index), finiteNumber(p.btc_index),
  ])])
}

/**
 * The latest day's move of a value, honest from day one: { change, pct, date, since } or null.
 *   With two or more daily closes: the last close against the one before (as the API's own day change), since = 'close'.
 *   With one daily close and an intraday series that starts at launch: that close against the starting money, since = 'launch'
 *   (the launch day's move). Label it with its date ("Last day · 25 Nov") unless `date` is today.
 * `launchAt` is overview.total.started_at: the intraday series counts as starting at launch only when its first point is that moment.
 */
export function dayMove({ key = 'total', daily, intraday, launchAt } = {}) {
  const get = valueOf(key)
  const rec = (Array.isArray(daily) ? daily : []).filter((p) => finiteNumber(get(p)) != null)
  if (rec.length >= 2) {
    const a = finiteNumber(get(rec.at(-2))), b = finiteNumber(get(rec.at(-1)))
    return { change: b - a, pct: a > 0 ? (b / a - 1) * 100 : null, date: rec.at(-1).date, since: 'close' }
  }
  if (rec.length !== 1) return null
  const first = intradayPoints(intraday, key)[0]
  const launch = parseDate(launchAt)
  if (!first || !launch || Math.abs(first.time - launch.getTime() / 1000) > 1) return null
  const a = finiteNumber(get(first)), b = finiteNumber(get(rec[0]))
  if (a == null || b == null) return null
  return { change: b - a, pct: a > 0 ? (b / a - 1) * 100 : null, date: rec[0].date, since: 'launch' }
}

/** The label of a day's move: 'Today' while its close is today's date in `zone` (New York for stock closes, 'UTC' for the crypto
    run's days), 'Last day · 26 Nov' when it is older, 'First day · 25 Nov' for the launch day's move, 'Today' when there is none. */
export function dayLabel(move, asOf, zone = NEW_YORK) {
  if (!move) return 'Today'
  if (move.since === 'launch') return `First day · ${dayMonth(move.date)}`
  return !move.date || move.date === localDate(asOf, zone) ? 'Today' : `Last day · ${dayMonth(move.date)}`
}

/**
 * A hero's first figure, `{ label, value, sub, tone, started }`, one rule for every hero:
 *   a day's move        -> dayLabel, the dollar change and the percent;
 *   day one             -> the launch day's move counts from the starting money, so it is the Since start figure again: show the
 *                          money the strategy started with instead ('Starting money' / '$129,645' / '25 Nov · 17:41' local), a
 *                          different true fact; from the second close it is the day's move again;
 *   no move             -> 'Today' and an en dash.
 * `start` is the starting money (`startValue(value, return since start)` in data/derive.js), `startedAt` the launch moment.
 */
export function dayFigure({ move, asOf, zone = NEW_YORK, start, startedAt }) {
  if (move?.since === 'launch' && finiteNumber(start) != null) return { label: 'Starting money', value: money(start), sub: startedAt ? stamp(startedAt) : '', tone: 'flat', started: true }
  if (!move) return { label: 'Today', value: DASH, sub: '', tone: 'flat', started: false }
  return { label: dayLabel(move, asOf, zone), value: signedMoney(move.change, 2), sub: pct(move.pct, 2), tone: tone(move.change), started: false }
}
