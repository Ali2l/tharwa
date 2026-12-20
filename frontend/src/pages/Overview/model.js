// Pure derivations for the Overview page. API-shaped input only; nothing here throws on null or missing data.
import { finiteNumber } from '../../utils/format.js'
import { dayFigure, dayMove, valueSeries } from '../../data/series.js'
import { startValue } from '../../data/derive.js'
import { DASH, pct, pts, tone } from '../../utils/figures.js'

const NEW_YORK = 'America/New_York'

/**
 * The hero's first figure: the latest day's move of the total, labelled as what it is (the shared rule, `dayFigure`).
 *   The API's own day change (close against close)  -> 'Today' while that close is New York's current date, else 'Last day · 26 Nov'
 *   no day change yet, one close and the launch     -> the launch day's move would repeat Since start, so: 'Starting money' and
 *                                                      the money the bot started with (from the second close it is a day's move)
 *   nothing to measure                              -> 'Today' with an en dash and 'No close yet' (or 'One close so far' when the
 *                                                      launch value is not known: the intraday series did not answer)
 * Daily closes are New York market dates, so "today" is New York's date of the as-of moment.
 */
export function todayFigure({ total, daily, intraday, asOf }) {
  const points = Array.isArray(daily) ? daily : []
  const closes = points.filter((p) => finiteNumber(p?.total) != null)
  const lastClose = closes.at(-1)?.date ?? null
  const move = finiteNumber(total?.day_change) != null
    ? { change: total.day_change, pct: total.day_change_pct, date: lastClose, since: 'close' }
    : dayMove({ key: 'total', daily: points, intraday, launchAt: total?.started_at })
  if (!move) return { label: 'Today', value: DASH, sub: closes.length ? 'One close so far' : 'No close yet', tone: 'flat' }
  return dayFigure({ move, asOf, zone: NEW_YORK, start: startValue(total?.value, total?.return_pct_since_start), startedAt: total?.started_at })
}

/**
 * The hero's 'Against benchmark': the total against the benchmark over the SAME window. The API measures the total's benchmark from
 * the first saved close to the latest (as each strategy's own comparison), and the total has no relative figure of its own, so the
 * total's side is measured over those closes too (never return since launch minus a benchmark since the first close: the launch-day
 * move would count on one side only). One close compares nothing yet: an en dash and 'benchmark from next close'.
 * `daily` is /api/v2/history points (undefined while loading: no figure yet).
 */
export function benchmarkFigure({ total, daily }) {
  if (!Array.isArray(daily)) return { value: DASH, sub: '', tone: 'flat' }
  const closes = daily.filter((p) => finiteNumber(p?.total) > 0)
  if (closes.length < 2) return { value: DASH, sub: closes.length === 1 ? 'comparison starts at the next close' : `halal list ${DASH}`, tone: 'flat' }
  const bench = finiteNumber(total?.benchmark_return_pct)
  const rel = bench == null ? null : (closes.at(-1).total / closes[0].total - 1) * 100 - bench
  const tn = rel == null ? 'flat' : tone(rel)
  return { value: pts(rel, 2), sub: `${rel == null ? '' : tn === 'down' ? 'behind · ' : 'ahead · '}halal list ${pct(bench, 2)}`, tone: tn }
}

/** A strategy tile's 'Vs benchmark': the API's relative points once the strategy has two saved closes (its daily sparkline), else
    null (an en dash). One close is the comparison's baseline: an older bot build sent 0.0 there, which is not a measurement. */
export const tileRelative = (sleeve) => ((sleeve?.sparkline?.filter((v) => finiteNumber(v) != null).length ?? 0) > 1 ? finiteNumber(sleeve?.relative_pts) : null)

/**
 * A strategy tile's sparkline (numbers). The API's daily sparkline once it has as many days as the value charts need;
 * before that the same strategy's since-launch line from the intraday series (the rule of `valueSeries`), so a young bot
 * still draws its first sessions. A strategy that is switched off keeps the API's own line (its money only waits in cash).
 */
export function sparkFor(sleeve, intraday, off) {
  const api = Array.isArray(sleeve?.sparkline) ? sleeve.sparkline : []
  if (off || !sleeve?.name) return api
  const s = valueSeries({ key: sleeve.name, daily: api.map((value) => ({ value })), intraday })
  return s.mode === 'intraday' ? s.points.map((p) => p.value) : api
}

/** Strategies whose line is left off the performance chart: switched off and never measured (no return of their own),
    so their value is untouched cash and an indexed line would read as a strategy earning 0%. */
export function idleStrategies(sleeves, offKeys) {
  return (sleeves ?? []).filter((s) => offKeys.includes(s.name) && finiteNumber(s.return_pct) == null).map((s) => s.name)
}

/** Rows without the given lines (their values become null; nothing else changes). Same array when there is nothing to drop. */
export function withoutLines(rows, keys) {
  if (!rows?.length || !keys.length) return rows
  return rows.map((r) => {
    const n = { ...r }
    for (const k of keys) n[k] = null
    return n
  })
}

/** Series keys with no value in any row (no line is drawn for them). */
export function emptyKeys(rows, keys) {
  return keys.filter((k) => !(rows ?? []).some((r) => finiteNumber(r[k]) != null))
}
