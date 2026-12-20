// Exchange sessions for the market clocks (local exchange minutes). Ported from the Terminal parent.
const H = (h, m = 0) => h * 60 + m
const NYSE_CLOSED = { '2026-11-26': 'Thanksgiving', '2026-12-25': 'Christmas', '2027-01-01': 'New Year' }
const NYSE_HALF = { '2026-11-27': true, '2026-12-24': true, '2027-11-26': true }

export const MARKETS = [
  {
    id: 'nyc', city: 'New York', short: 'NYC', tz: 'America/New_York',
    sessions: (wd, iso) => {
      if (wd === 0 || wd === 6 || NYSE_CLOSED[iso]) return []
      const close = NYSE_HALF[iso] ? H(13) : H(16)
      return [[H(4), H(9, 30), 'pre'], [H(9, 30), close, 'open'], [close, NYSE_HALF[iso] ? H(17) : H(20), 'after']]
    },
    holidayNote: (iso) => NYSE_CLOSED[iso] ?? null,
  },
  { id: 'ldn', city: 'London', short: 'LDN', tz: 'Europe/London',
    sessions: (wd) => (wd === 0 || wd === 6 ? [] : [[H(8), H(16, 30), 'open']]) },
  { id: 'tky', city: 'Tokyo', short: 'TKY', tz: 'Asia/Tokyo',
    sessions: (wd) => (wd === 0 || wd === 6 ? [] : [[H(9), H(11, 30), 'open'], [H(11, 30), H(12, 30), 'lunch'], [H(12, 30), H(15, 30), 'open']]) },
  { id: 'ruh', city: 'Riyadh', short: 'RUH', tz: 'Asia/Riyadh', home: true,
    sessions: (wd) => (wd === 5 || wd === 6 ? [] : [[H(10), H(15), 'open']]) },
]

const fmtCache = new Map()
function partsFmt(tz) {
  let f = fmtCache.get(tz)
  if (!f) {
    f = new Intl.DateTimeFormat('en-US', { timeZone: tz, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', weekday: 'short' })
    fmtCache.set(tz, f)
  }
  return f
}
const WD = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']

export function localTime(date, tz) {
  const p = {}
  for (const x of partsFmt(tz).formatToParts(date)) p[x.type] = x.value
  return { y: +p.year, mo: +p.month, d: +p.day, h: +p.hour % 24, m: +p.minute, s: +p.second, wd: WD.indexOf(p.weekday), iso: `${p.year}-${p.month}-${p.day}` }
}
function shiftDay(t, n) {
  const dt = new Date(Date.UTC(t.y, t.mo - 1, t.d + n))
  return { wd: dt.getUTCDay(), iso: dt.toISOString().slice(0, 10) }
}

/** { phase: 'pre'|'open'|'lunch'|'after'|'closed', time, nextMs, nextLabel, note } */
export function marketStatus(mkt, now) {
  const t = localTime(now, mkt.tz)
  const nowMin = t.h * 60 + t.m + t.s / 60
  const p2 = (n) => String(n).padStart(2, '0')
  const time = `${p2(t.h)}:${p2(t.m)}:${p2(t.s)}`
  const today = mkt.sessions(t.wd, t.iso)
  const cur = today.find(([a, b]) => nowMin >= a && nowMin < b)
  const phase = cur ? cur[2] : 'closed'
  if (phase === 'open' || phase === 'lunch') {
    const lastOpen = [...today].reverse().find((s) => s[2] === 'open')
    return { phase, time, nextMs: (lastOpen[1] - nowMin) * 60000, nextLabel: 'closes in', note: null }
  }
  for (let n = 0; n < 8; n++) {
    const day = n === 0 ? { wd: t.wd, iso: t.iso } : shiftDay(t, n)
    const open = mkt.sessions(day.wd, day.iso).find((s) => s[2] === 'open' && (n > 0 || s[0] > nowMin))
    if (open) {
      const ms = (n * 1440 + open[0] - nowMin) * 60000
      const tomorrow = shiftDay(t, 1)
      const note = mkt.holidayNote?.(tomorrow.iso) ?? mkt.holidayNote?.(t.iso) ?? null
      const when = n >= 2 ? WD[day.wd] : null
      return { phase, time, nextMs: ms, nextLabel: when ? `opens ${when} in` : 'opens in', note }
    }
  }
  return { phase, time, nextMs: 0, nextLabel: '', note: null }
}

export const SESSION_LABEL = { pre: 'Pre-market', open: 'Open', lunch: 'Lunch', after: 'After hours', closed: 'Closed', always: '24 / 7' }

/** Next UTC daily time, e.g. "00:05". */
export function nextUtcDaily(now, hhmmStr) {
  const [h, m] = hhmmStr.split(':').map(Number)
  const d = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(), h, m))
  if (d.getTime() <= now.getTime()) d.setUTCDate(d.getUTCDate() + 1)
  return d
}
