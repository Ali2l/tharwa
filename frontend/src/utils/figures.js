// Display formatters for the design layer: true minus signs, mono-friendly, null-safe.
// (utils/format.js is the API layer's own formatter and is kept as copied.)
import { finiteNumber, parseDate } from './format.js'
import { localTime } from '../design/markets.js'

export const MINUS = '−'
export const DASH = '–'

const nf = {}
function fmt(n, d) {
  return (nf[d] ??= new Intl.NumberFormat('en-US', { minimumFractionDigits: d, maximumFractionDigits: d })).format(n)
}
const sign = (n, text, plus) => (Number(text.replace(/,/g, '')) === 0 ? '' : n < 0 ? MINUS : plus ? '+' : '')

/** 1234.5 -> "1,234.50" */
export function num(v, d = 2) {
  const n = finiteNumber(v)
  if (n === null) return DASH
  const t = fmt(Math.abs(n), d)
  return (n < 0 && Number(t.replace(/,/g, '')) !== 0 ? MINUS : '') + t
}
/** $105,310 */
export function money(v, d = 0) {
  const n = finiteNumber(v)
  if (n === null) return DASH
  const t = fmt(Math.abs(n), d)
  return (n < 0 && Number(t.replace(/,/g, '')) !== 0 ? MINUS : '') + '$' + t
}
/** +$5.63 / −$12.00 */
export function signedMoney(v, d = 2) {
  const n = finiteNumber(v)
  if (n === null) return DASH
  const t = fmt(Math.abs(n), d)
  return sign(n, t, true) + '$' + t
}
/** Percentage points already in % units: +5.31% */
export function pct(v, d = 2, plus = true) {
  const n = finiteNumber(v)
  if (n === null) return DASH
  const t = fmt(Math.abs(n), d)
  return sign(n, t, plus) + t + '%'
}
/** +1.9 pts */
export function pts(v, d = 1) {
  const n = finiteNumber(v)
  if (n === null) return DASH
  const t = fmt(Math.abs(n), d)
  return sign(n, t, true) + t + ' pts'
}
export function price(v) {
  const n = finiteNumber(v)
  if (n === null) return DASH
  return fmt(n, n >= 10 ? 2 : n >= 1 ? 3 : 4)
}
export function qty(v) {
  const n = finiteNumber(v)
  if (n === null) return DASH
  return fmt(n, n >= 100 ? 1 : n >= 1 ? 3 : 5)
}
/** Fractional share counts without padding zeros: 0.12 -> "0.12", 12 -> "12", 12.3456 -> "12.346" */
export function shares(v) {
  const n = finiteNumber(v)
  if (n === null) return DASH
  return new Intl.NumberFormat('en-US', { maximumFractionDigits: 4 }).format(n)
}
/** 'up' | 'down' | 'flat' for tinting */
export function tone(v, eps = 0.005) {
  const n = finiteNumber(v)
  if (n === null || Math.abs(n) < eps) return 'flat'
  return n > 0 ? 'up' : 'down'
}

const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
/** A CALENDAR date: '2026-11-25' -> '25 Nov' (the date as written, in no time zone). For a moment (a timestamp) use `localDay` or `stamp`. */
export function dayMonth(d) {
  const x = typeof d === 'string' ? new Date(d.length === 10 ? d + 'T12:00:00Z' : d) : d
  return `${x.getUTCDate()} ${MON[x.getUTCMonth()]}`
}

/* ---- Moments: the viewer's local time, one formatter for the whole dashboard ----
   A moment (as-of, when something happened, up since) is shown in the viewer's own time zone. A screen names that zone once,
   on its hero as-of line (`stamp(d, { zone: true })`); feeds, tables and pills show bare local times. Times that belong to a
   market keep that market's label instead ('10:00 New York' for the rebalance, 'ET' for the AI judge, '00:05 UTC' for the crypto run).
   Every helper takes a Date, an ISO timestamp or a naive UTC timestamp, and an optional IANA zone (tests; default: the viewer's). */
export const VIEWER_ZONE = (() => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC' } catch { return 'UTC' } })()
const p2 = (n) => String(n).padStart(2, '0')
const toMoment = (d) => (d instanceof Date ? (Number.isFinite(d.getTime()) ? d : null) : parseDate(typeof d === 'number' ? new Date(d) : d))
const parts = (d, tz) => localTime(d, tz ?? VIEWER_ZONE)

/** The viewer's zone in plain words: 'Asia/Riyadh' -> 'Riyadh', 'America/New_York' -> 'New York', 'UTC' -> 'UTC'. */
export function zoneLabel(tz = VIEWER_ZONE) {
  const z = String(tz || 'UTC')
  if (/^(Etc\/)?(UTC|GMT|Universal|Zulu)$/i.test(z)) return 'UTC'
  const fixed = /^Etc\/GMT([+-])(\d+)$/.exec(z) // POSIX sign is inverted: Etc/GMT-3 is three hours ahead
  if (fixed) return `UTC${fixed[1] === '-' ? '+' : MINUS}${fixed[2]}`
  return z.split('/').at(-1).replace(/_/g, ' ')
}
/** Local clock of a moment: '18:05' (24 h). `seconds` adds ':07'. '–' when the moment is unreadable. */
export function hhmm(d, tz, seconds = false) {
  const x = toMoment(d)
  if (!x) return DASH
  const t = parts(x, tz)
  return `${p2(t.h)}:${p2(t.m)}${seconds ? `:${p2(t.s)}` : ''}`
}
/** Local calendar day of a moment: '26 Nov'. */
export function localDay(d, tz) {
  const x = toMoment(d)
  if (!x) return DASH
  const t = parts(x, tz)
  return `${t.d} ${MON[t.mo - 1]}`
}
/** Local calendar date of a moment as 'YYYY-MM-DD' (null when unreadable). */
export function localDate(d, tz) {
  const x = toMoment(d)
  return x ? parts(x, tz).iso : null
}
/** A moment in one line: '26 Nov · 06:07'; with { zone: true } '26 Nov · 06:07 Riyadh' (once per screen, on the hero as-of). */
export function stamp(d, { zone = false, tz } = {}) {
  const x = toMoment(d)
  if (!x) return DASH
  return `${localDay(x, tz)} · ${hhmm(x, tz)}${zone ? ` ${zoneLabel(tz ?? VIEWER_ZONE)}` : ''}`
}
/** "Today 00:05", "Yesterday 20:16", "20 Nov" relative to `now`, in the viewer's local days. */
export function relDay(d, now, tz) {
  const x = toMoment(d), n = toMoment(now)
  if (!x || !n) return DASH
  const a = parts(x, tz), b = parts(n, tz)
  const days = Math.round((Date.UTC(b.y, b.mo - 1, b.d) - Date.UTC(a.y, a.mo - 1, a.d)) / 86_400_000)
  if (days === 0) return `Today ${hhmm(x, tz)}`
  if (days === 1) return `Yesterday ${hhmm(x, tz)}`
  return localDay(x, tz)
}
/** The label of one chart point: a time-stamped point (from the intraday series) reads '25 Nov · 18:05' in local time,
    a dated one '25 Nov'. Use it for legends, readouts and tooltips so both kinds of series read right. */
export function pointLabel(row, tz) {
  if (!row) return DASH
  if (typeof row.time === 'number') return stamp(new Date(row.time * 1000), { tz })
  if (row.at) return stamp(row.at, { tz })
  return row.date ? dayMonth(row.date) : DASH
}
/** 93784000 ms -> "1d 02h 03m"; under an hour shows seconds */
export function countdown(ms, withSeconds = true) {
  if (ms < 0) ms = 0
  const s = Math.floor(ms / 1000)
  const d = Math.floor(s / 86400)
  const h = Math.floor((s % 86400) / 3600)
  const m = Math.floor((s % 3600) / 60)
  const sec = s % 60
  const p = (n) => String(n).padStart(2, '0')
  if (d > 0) return `${d}d ${p(h)}h ${p(m)}m`
  if (h > 0) return withSeconds ? `${h}h ${p(m)}m ${p(sec)}s` : `${h}h ${p(m)}m`
  return `${m}m ${p(sec)}s`
}
/** The New York market phase in plain words. The bot sends 'pre_market' | 'market_open' | 'after_hours' | 'overnight'
    (overnight also covers weekends and holidays: the market is closed). Older spellings are kept. Prefer `phaseLabel(value)`. */
export const PHASE_LABEL = {
  pre_market: 'Pre-market', market_open: 'Market open', after_hours: 'After hours', overnight: 'Market closed',
  PRE_MARKET: 'Pre-market', MARKET_OPEN: 'Market open', OPEN: 'Market open', REGULAR: 'Market open',
  AFTER_HOURS: 'After hours', OVERNIGHT: 'Market closed', CLOSED: 'Market closed', UNKNOWN: 'Phase unknown',
}
/** phaseLabel('overnight') -> 'Market closed'. Null/empty -> null (say "Connecting" or "–" yourself); an unknown value -> its words. */
export function phaseLabel(value) {
  if (value == null || value === '') return null
  const v = String(value).trim()
  const known = PHASE_LABEL[v] ?? PHASE_LABEL[v.toLowerCase()]
  if (known) return known
  const words = v.replace(/[_-]+/g, ' ').toLowerCase()
  return words.charAt(0).toUpperCase() + words.slice(1)
}
