import { MARKETS, localTime } from '../design/markets.js'

const DAY_MS = 86_400_000
const MINUTE_MS = 60_000
const nyc = MARKETS.find((market) => market.id === 'nyc')

// New York's offset at noon is stable throughout each regular trading session,
// including the sessions on either side of a daylight-saving change.
function sessionMoment(date, minutes) {
  const noon = localTime(new Date(`${date}T12:00:00Z`), nyc.tz)
  const offset = 12 * 60 - (noon.h * 60 + noon.m)
  return Date.parse(`${date}T00:00:00Z`) + (minutes + offset) * MINUTE_MS
}

function interpolate(previous, current, progress) {
  if (progress === 0) return Number.isFinite(previous) ? previous : null
  if (progress === 1) return Number.isFinite(current) ? current : null
  if (!Number.isFinite(previous) || !Number.isFinite(current)) return null
  const smooth = progress * progress * (3 - 2 * progress)
  return Math.round((previous + (current - previous) * smooth) * 100) / 100
}

/** Deterministic sample valuations; session closes preserve the daily fixture exactly. */
export function createIntradayFixture(data) {
  const { overview, history } = data
  const asOf = overview.as_of
  const daily = history.points
  if (!daily.length) {
    const at = overview.total.started_at
    return {
      resolution: '5Min', from: at, as_of: asOf,
      points: [{ at, total: overview.total.value,
        sleeves: Object.fromEntries(overview.sleeves.map((sleeve) => [sleeve.name, sleeve.cash])) }],
      reason: null,
    }
  }

  // Thirty inclusive calendar dates ending on the last sample date. Weekend daily
  // observations still supply the following session's starting value.
  const cutoff = new Date(Date.parse(`${daily.at(-1).date}T00:00:00Z`) - 29 * DAY_MS).toISOString().slice(0, 10)
  const points = []
  for (let index = 0; index < daily.length; index++) {
    const current = daily[index]
    if (current.date < cutoff) continue
    const weekday = new Date(`${current.date}T12:00:00Z`).getUTCDay()
    const session = nyc.sessions(weekday, current.date).find(([, , phase]) => phase === 'open')
    if (!session) continue
    const [open, close] = session
    const previous = daily[index - 1] ?? current
    const minutes = []
    for (let minute = open; minute < close; minute += 60) minutes.push(minute)
    minutes.push(close)
    for (const minute of minutes) {
      const at = sessionMoment(current.date, minute)
      if (at > Date.parse(asOf)) continue
      const progress = (minute - open) / (close - open)
      points.push({
        at: new Date(at).toISOString(),
        total: interpolate(previous.total, current.total, progress),
        sleeves: Object.fromEntries(Object.keys(current.sleeves).map((name) => [
          name, interpolate(previous.sleeves?.[name], current.sleeves[name], progress),
        ])),
      })
    }
  }
  return { resolution: '1Hour', from: points[0]?.at ?? asOf, as_of: asOf, points, reason: null }
}
