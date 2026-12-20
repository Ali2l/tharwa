// Crypto page derivations. Pure, API-shaped input only, never throw on empty or null input:
// a missing number stays null (shown as "–"), an empty list stays [].
import { finiteNumber } from '../../utils/format.js'

/** 'BTC/USDT' -> 'BTC' */
export const coinOf = (pair) => String(pair ?? '').split('/')[0] || '–'

/** Return (%) of an indexed series between its first and its latest daily row, like the API's own benchmark returns.
    Null when either end is missing (an incomplete latest index gives no comparison, never a stale one). */
export function indexReturn(points, key) {
  if (!Array.isArray(points) || points.length < 2) return null
  const a = finiteNumber(points[0]?.[key]), b = finiteNumber(points.at(-1)?.[key])
  return a == null || b == null || a <= 0 ? null : (b / a - 1) * 100
}

export { dayChange } from '../../data/derive.js'

/** Daily rows that carry a reading of `key` (> 0): the shared rule (data/series.js). A comparison needs two readings. */
export { readings } from '../../data/series.js'

/** True when every plotted value is finite and the same (to the cent): an all-cash strategy draws a level line. */
export function isLevel(points, key = 'value') {
  const vals = (points ?? []).map((p) => finiteNumber(p?.[key]))
  return vals.length > 1 && vals.every((v) => v != null) && Math.max(...vals) - Math.min(...vals) < 0.005
}

/** Rows for ProChart: the strategy, the coin basket and Bitcoin, each indexed to 100 at the first date all three exist;
    drop from peak of the strategy value; points against the basket and against Bitcoin. A missing day stays null (the line breaks).
    A line that never has a value (Bitcoin or the basket in time-stamped points) stays null instead of blanking the chart. */
export function cryptoRows(points) {
  if (!Array.isArray(points) || !points.length) return []
  const pick = { crypto: (p) => p.value, basket: (p) => p.benchmark_index, btc: (p) => p.btc_index }
  const live = Object.keys(pick).filter((k) => points.some((p) => finiteNumber(pick[k](p)) > 0))
  if (!live.includes('crypto')) return []
  const first = points.find((p) => live.every((k) => finiteNumber(pick[k](p)) > 0))
  if (!first) return []
  const base = Object.fromEntries(live.map((k) => [k, finiteNumber(pick[k](first))]))
  let peak = -Infinity
  return points.map((p) => {
    const row = { date: p.date, isIndexBase: p === first }
    if (p.time != null) { row.time = p.time; row.at = p.at }
    for (const [k, f] of Object.entries(pick)) { const v = finiteNumber(f(p)); row[k] = v == null || base[k] == null ? null : (v / base[k]) * 100 }
    const v = finiteNumber(p.value)
    if (v != null) peak = Math.max(peak, v)
    row.drawdown = v == null ? null : (v / peak - 1) * 100
    row.vsBasket = row.crypto == null || row.basket == null ? null : row.crypto - row.basket
    row.vsBtc = row.crypto == null || row.btc == null ? null : row.crypto - row.btc
    return row
  })
}
export function cryptoRowsKey(rows) {
  if (!rows?.length) return 'empty'
  return JSON.stringify(rows.map((r) => [r.time, r.at, r.date, r.isIndexBase, r.crypto, r.basket, r.btc, r.drawdown, r.vsBasket, r.vsBtc]))
}

/** The 20 coins in volume order (unknown rank last), each with its held position (if any). */
export function coinsByRank(universe, positions) {
  const pos = new Map((positions ?? []).map((p) => [p.pair, p]))
  return [...(universe ?? [])]
    .sort((a, b) => (finiteNumber(a.volume_rank) ?? 1e9) - (finiteNumber(b.volume_rank) ?? 1e9))
    .map((c) => ({ ...c, sym: coinOf(c.pair), position: pos.get(c.pair) ?? null, days: finiteNumber(c.days_since_flip) }))
}

/** Market mood: how many coins trend up, down, or have no data, and how many are held. */
export function moodOf(universe) {
  const list = universe ?? []
  return {
    total: list.length,
    up: list.filter((c) => c.state === 'bull').length,
    down: list.filter((c) => c.state === 'bear').length,
    unknown: list.filter((c) => c.state !== 'bull' && c.state !== 'bear').length,
    held: list.filter((c) => c.held).length,
  }
}

// Skip reasons come from the bot as free text; the owner sees short plain words. Unknown reasons pass through, shortened.
const REASONS = [
  [/bearish|trend down/i, 'Trend down'],
  [/no new bullish|bullish transition|no buy signal/i, 'No new turn up'],
  [/no free slot/i, 'No free slot'],
  [/^paused$|\bpaused\b/i, 'Paused'],
  [/insufficient cash/i, 'Not enough cash'],
  [/signal history|365 daily/i, 'Too little history'],
  [/entry volume/i, 'No volume data'],
  [/no longer tradable|unsupported|invalid symbol|-1121/i, 'Not tradable'],
  [/young listing|listed \d+ days? ago/i, 'Too new'],
  [/top-?\d+ .*market value/i, (t) => `Outside top ${/top-?(\d+)/i.exec(t)[1]}`],
  [/not crypto|stable|wrapped/i, 'Not a coin'],
  [/excluded/i, 'Excluded'],
  [/execution price|latest price|price missing/i, 'No price'],
  [/candle|kline|price data|daily bars|stale/i, 'No daily data'],
  [/data quality|quote volume|contiguous|invalid/i, 'Bad data'],
]
export function reasonWords(text) {
  const t = String(text ?? '').trim()
  if (!t) return 'No reason given'
  for (const [re, words] of REASONS) if (re.test(t)) return typeof words === 'function' ? words(t) : words
  const short = t.split(/[;(]/)[0].replace(/\.$/, '').trim()
  return short.length > 36 ? `${short.slice(0, 35)}…` : short
}

/* Why coins were left out of the list before the daily rule ran (the bot's own categories, counted per run).
   'not crypto' is the market-value gate: the coin is not in the top N coins by market value (N from the example text or settings). */
const LEFT_OUT = [
  ['not crypto', (n) => (n ? `Outside top ${n}` : 'Not a top coin')],
  ['excluded', () => 'Excluded'],
  ['young listing', () => 'Too new'],
  ['data quality', () => 'Bad data'],
  ['unsupported symbol', () => 'Not tradable'],
]
const LEFT_OUT_OF = (text) => {
  const t = String(text ?? '')
  if (/top-?\d+ .*market value|not crypto/i.test(t)) return 'not crypto'
  if (/excluded/i.test(t)) return 'excluded'
  if (/young listing|listed \d+ days? ago/i.test(t)) return 'young listing'
  if (/unsupported|invalid symbol|-1121/i.test(t)) return 'unsupported symbol'
  return null
}

/**
 * The run's `universe_skipped` -> [{ key, words, count, coins }] biggest first, categories with no coin left out dropped,
 * each with the example coins the bot listed for it. Null when the run carries no category counts (older runs: show the examples only).
 * `pool` is settings.crypto_swing.market_cap_pool (used when no example names the number).
 */
export function leftOutGroups(skipped, pool) {
  const cats = skipped?.categories
  if (!cats || typeof cats !== 'object') return null
  const examples = Object.entries(skipped.examples ?? {})
  const n = examples.map(([, r]) => /top-?(\d+)/i.exec(String(r))?.[1]).find(Boolean) ?? finiteNumber(pool)
  const known = new Map(LEFT_OUT)
  const rows = Object.entries(cats)
    .map(([key, c]) => ({ key, count: finiteNumber(c) }))
    .filter((r) => r.count > 0)
    .map((r) => ({
      ...r,
      words: known.has(r.key) ? known.get(r.key)(n) : reasonWords(r.key),
      coins: examples.filter(([, why]) => LEFT_OUT_OF(why) === r.key).map(([pair]) => coinOf(pair)),
    }))
  return rows.sort((a, b) => b.count - a.count)
}

/** { 'PAIR': reason } -> [{ words, coins: ['ADA', ...] }] grouped by plain reason, biggest group first. */
export function groupReasons(map) {
  const groups = new Map()
  for (const [pair, reason] of Object.entries(map ?? {})) {
    const w = reasonWords(reason)
    if (!groups.has(w)) groups.set(w, [])
    groups.get(w).push(coinOf(pair))
  }
  return [...groups.entries()].map(([words, coins]) => ({ words, coins })).sort((a, b) => b.coins.length - a.coins.length)
}

/** A finished run that bought nothing and skipped nothing: no coin turned up that day. The rule buys only a fresh turn up, and a
    coin it could not judge or could not buy (no data, no free slot, paused) is always listed as skipped, so an empty list is a fact. */
export function noTurnUp(run) {
  return !!run && !run.aborted_reason && !(run.buys ?? []).length && !Object.keys(run.skipped ?? {}).length
}

/** A fill's money value (quantity x price), or null. */
export function fillValue(f) {
  const q = finiteNumber(f?.quantity), p = finiteNumber(f?.price)
  return q == null || p == null ? null : q * p
}

/**
 * Today's daily run is not recorded (true/false): the last run is from an earlier UTC day and the time for today's run, with its
 * retries, has passed (run time + retry minutes x tries per day from the settings; one hour when they are unknown). A run two or
 * more days old is late at any hour. `now` is a Date (the data's as-of moment); `cfg` is settings.crypto_swing.
 */
export function runLate(run, now, cfg) {
  if (!run?.date || !(now instanceof Date) || !Number.isFinite(now.getTime())) return false
  const runDay = Date.parse(`${run.date}T00:00:00Z`)
  const today = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate())
  if (!Number.isFinite(runDay)) return false
  const days = Math.round((today - runDay) / 86_400_000)
  if (days <= 0) return false
  if (days >= 2) return true
  const runMin = minutesOf(cfg?.run_after_utc)
  if (runMin == null) return false
  const retry = finiteNumber(cfg?.retry_minutes), tries = finiteNumber(cfg?.max_attempts_per_day)
  const grace = retry > 0 && tries > 0 ? retry * tries : 60
  return now.getUTCHours() * 60 + now.getUTCMinutes() >= Math.min(24 * 60 - 1, runMin + grace)
}

/** Minutes of the UTC day for "HH:MM" (null when malformed). */
export function minutesOf(hhmmStr) {
  const m = /^(\d{1,2}):(\d{2})$/.exec(String(hhmmStr ?? '').trim())
  if (!m) return null
  const h = Number(m[1]), mm = Number(m[2])
  return h < 24 && mm < 60 ? h * 60 + mm : null
}
