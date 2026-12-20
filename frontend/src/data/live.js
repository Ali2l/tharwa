// The live estimate (GET /api/v2/live). It is display only: it is shown next to the official figures, never in a chart, a table total or a comparison.
// Pure logic: when the estimate shows, the words around it, and when it has gone stale. Components only draw what comes out of here.
import { hhmm, localDate, money, pct, signedMoney } from '../utils/figures.js'

export const STALE_MS = 5 * 60 * 1000
export const STRATEGIES = ['hold', 'hunt', 'crypto']
const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
const DAY = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']

const num = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : null)
const moment = (v) => { if (!v) return null; const d = new Date(v); return Number.isNaN(d.getTime()) ? null : d }

/** The block of one scope: 'total' or a strategy key. */
function blockOf(raw, scope) {
  if (!raw || typeof raw !== 'object') return null
  const b = scope === 'total' ? raw.total : raw.strategies?.[scope]
  return b && typeof b === 'object' ? b : null
}

/** Does Crypto hold anything? Crypto trades around the clock, so its estimate shows at any hour. */
export const cryptoHeld = (raw) => (num(raw?.strategies?.crypto?.positions) ?? 0) > 0

/** Is this scope allowed to show an estimate now? Honor an explicit official-only server answer; legacy answers use the market and holdings. */
export function eligible(raw, scope) {
  if (!raw || blockOf(raw.today, scope)?.estimate === false) return false
  const open = raw.market === 'open'
  if (scope === 'crypto') return cryptoHeld(raw)
  if (scope === 'total') return open || cryptoHeld(raw)
  return open && (num(raw.strategies?.[scope]?.positions) ?? 1) > 0
}

/**
 * What to show for one scope, or null for nothing.
 *   { kind: 'pending' }  prices are not in yet (as_of is null): "getting prices…", for one answer only
 *   { kind: 'figure', scope, liveValue, usd, pct, direction, asOf, priced, positions, stale }
 * `raw` is the last answer (undefined before the first answer: nothing). `nullPolls` is how many answers in a row had no as_of.
 */
export function liveFigure(raw, scope, { nullPolls = 0 } = {}) {
  if (!raw || !eligible(raw, scope)) return null
  const block = blockOf(raw, scope)
  if (!block) return null
  const asOf = moment(raw.as_of)
  if (!asOf) return nullPolls <= 1 ? { kind: 'pending' } : null
  const liveValue = num(block.live_value), usd = num(block.change_usd)
  if (liveValue == null || usd == null) return null
  const staleSymbols = Array.isArray(block.stale_symbols) ? block.stale_symbols.length : 0
  const positions = num(block.positions)
  const priced = num(block.priced) ?? (positions == null ? null : Math.max(0, positions - staleSymbols))
  const today = dayTile(raw, scope)
  const shownChange = today?.change ?? usd
  return {
    kind: 'figure', scope, liveValue, officialValue: num(block.official_value), usd, pct: num(block.change_pct),
    direction: Math.abs(shownChange) < 0.5 ? 'flat' : shownChange > 0 ? 'up' : 'down',
    asOf, priced, positions, stale: staleSymbols, today,
  }
}

/** The older the prices, the less they say: stale when the answer is more than five minutes old (or its time is in the future by a lot: also not to be trusted). */
export const isStale = (asOf, now) => !asOf || !now || now.getTime() - asOf.getTime() > STALE_MS

/** "as of 22:27", or "prices from 21:55" once stale. Local time of the viewer. */
export function asOfText(asOf, now) {
  if (!asOf) return ''
  return isStale(asOf, now) ? `prices from ${hhmm(asOf)}` : `as of ${hhmm(asOf)}`
}

/** The words of the line: { lead: 'Right now about', value: '$136,040', move: 'up $1,499 (+1.1%) today' }. */
export function liveWords(fig) {
  if (!fig || fig.kind !== 'figure') return null
  const usd = fig.today?.change ?? fig.usd
  const sharePct = fig.today ? fig.today.pct : fig.pct
  const abs = Math.abs(usd)
  const dollars = money(abs, abs < 10 ? 2 : 0)
  const digits = sharePct != null && Math.abs(sharePct) < 0.1 ? 2 : 1
  const share = sharePct == null ? '' : ` (${pct(sharePct, digits)})`
  const when = !fig.today ? 'since the last record' : fig.today.mode === 'last' ? 'at the last trading close'
    : fig.today.mode === 'close' ? 'today at the close' : 'today'
  const move = fig.direction === 'flat' ? `unchanged ${when}` : `${fig.direction === 'up' ? 'up' : 'down'} ${dollars}${share} ${when}`
  return { lead: 'Right now about', value: money(fig.liveValue, 0), move }
}

/** "23 of 25 priced", only when some holdings are stale (their official price is used instead). */
export function pricedNote(fig) {
  if (!fig || fig.kind !== 'figure' || !fig.stale || fig.positions == null || fig.priced == null) return null
  return `${fig.priced} of ${fig.positions} priced`
}

/** "Fri 27 Nov" for a date 'YYYY-MM-DD' (a calendar date, never shifted by the viewer's zone), or null. */
export function closeDayText(date) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(date ?? ''))
  if (!m) return null
  const d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3], 12))
  if (Number.isNaN(d.getTime())) return null
  return `${DAY[d.getUTCDay()]} ${d.getUTCDate()} ${MON[d.getUTCMonth()]}`
}

const NEW_YORK = 'America/New_York'
const SESSION_OVER = '16:05' // New York clock: after this the day's session counts as finished

/**
 * The days of the closes ('YYYY-MM-DD', New York market days), oldest first, from data the page already has. The daily series carries the last
 * total over weekends and holidays, so its dates alone are not closes; the since-launch market bars are: a day that has bars and is over.
 * Today counts only once its session has finished (after 16:05 New York). Without bars: the weekdays of the daily series that are over.
 */
export function closeDays({ intraday, daily, now = new Date() } = {}) {
  const today = localDate(now, NEW_YORK)
  const over = hhmm(now, NEW_YORK) >= SESSION_OVER
  const finished = (d) => d != null && (d < today || (d === today && over))
  const days = new Set()
  for (const p of Array.isArray(intraday?.points) ? intraday.points : []) {
    if (num(p?.total) != null) { const d = localDate(p.at, NEW_YORK); if (finished(d)) days.add(d) }
  }
  if (days.size) return [...days].sort()
  return (Array.isArray(daily) ? daily : [])
    .filter((p) => (num(p?.total) ?? num(p?.value)) != null && /^\d{4}-\d{2}-\d{2}/.test(String(p?.date ?? '')))
    .map((p) => String(p.date).slice(0, 10))
    .filter((d) => { const w = new Date(`${d}T12:00:00Z`).getUTCDay(); return w >= 1 && w <= 5 && finished(d) })
    .sort()
}

/** The day of the last close, or null. */
export const lastCloseDay = (input) => closeDays(input).at(-1) ?? null

/**
 * The server computes today's change from each strategy's own daily baseline.
 * This formatter only presents live.today; absent/unknown figures keep the page's usual official figure.
 */
export function dayTile(raw, scope = 'total') {
  const today = blockOf(raw?.today, scope)
  const change = num(today?.change_usd), share = num(today?.change_pct)
  const basis = today?.basis
  if (change == null) return null
  const sign = (v) => (v > 0.005 ? 'up' : v < -0.005 ? 'down' : 'flat')
  const dollars = (v) => signedMoney(v, Math.abs(v) >= 100 ? 0 : 2)
  const shortDollars = (v) => signedMoney(v, Math.abs(v) >= 100 || Math.abs(v - Math.round(v)) < 0.005 ? 0 : 2)
  const live = ['live', 'live_from_previous', 'close_plus_live'].includes(basis)
  const close = basis === 'close'
  const last = basis === 'last_trading_day'
  const estimate = today.estimate === true
  const split = basis === 'close_plus_live'
    ? [['close', num(today.recorded_usd)], ['since then', num(today.since_record_usd)]]
      .filter(([, value]) => value != null && Math.abs(value) >= 0.005)
      .map(([label, value]) => `${label} ${shortDollars(value)}`)
    : []
  const shareText = share == null ? '' : live ? `(${pct(share, Math.abs(share) < 0.1 ? 2 : 1)})` : pct(share, 2)
  const sub = [...(basis === 'close_plus_live' ? split : [shareText]), estimate ? 'estimate' : ''].filter(Boolean).join(' · ')
  const note = live ? split.join(' · ') : close ? 'The official change recorded at today’s close.' : last ? 'The official change at the last trading close.' : ''
  return {
    mode: live ? 'live' : close ? 'close' : last ? 'last' : 'today',
    label: live ? 'Today, so far' : close ? 'Today at the close' : last ? `Last trading day · ${closeDayText(today.day) ?? '–'}` : 'Today',
    change, pct: share, value: dollars(change), sub, tone: sign(change),
    note: [note, estimate ? 'estimate' : ''].filter(Boolean).join(' · '),
  }
}

/** The Today page consumes the same result; a past day always keeps its saved figure. */
export function todayHeroFigure({ tile, official, isToday }) {
  return isToday && tile ? { kind: 'change', value: tile.change, pct: tile.pct, label: tile.label, note: tile.note } : official
}

/** Today's movers for the block: { best, worst } with at most five each, nothing when the estimate is not showing.
    `strategy` narrows them to one strategy. Rows keep the API's order; a row without a percentage is dropped. */
export function liveMovers(raw, { strategy = null, limit = 5 } = {}) {
  const empty = { best: [], worst: [] }
  if (!raw || !moment(raw.as_of)) return empty
  const clean = (rows, dir) => (Array.isArray(rows) ? rows : [])
    .filter((r) => r && typeof r.symbol === 'string' && num(r.change_pct) != null && (!strategy || r.strategy === strategy))
    .map((r) => ({ symbol: r.symbol, strategy: r.strategy ?? null, pct: r.change_pct, usd: num(r.change_usd) }))
    .sort((a, b) => dir * (b.pct - a.pct))
    .slice(0, limit)
  return { best: clean(raw.movers?.best, 1), worst: clean(raw.movers?.worst, -1) }
}
export const hasMovers = (m) => m.best.length + m.worst.length > 0
