// Hunting page: pure derivations over API-shaped data. Never throw on empty or null input; a missing number stays null.
import { finiteNumber } from '../../utils/format.js'
import { MARKETS, localTime } from '../../design/markets.js'
import { groupOf as sharedGroupOf, picksFor, plainWords, reasonOf } from '../../data/derive.js'

export { picksFor }
import { localDay, pct, price, pts, qty } from '../../utils/figures.js'

export const ET = 'America/New_York'
const DAY = 86_400_000
const NYC = MARKETS.find((m) => m.id === 'nyc')

export const KIND_LABEL = { enter_now: 'Enter now', wait_for_trigger: 'Waits for a sign' }
export const CONVICTION_LEVEL = { low: 1, medium: 2, high: 3 }
export const CONVICTION_LABEL = { low: 'Low', medium: 'Medium', high: 'High' }
export const GROUPS = [
  { key: 'waiting', label: 'Waiting for a sign', short: 'Waiting' },
  { key: 'open', label: 'Open', short: 'Open' },
  { key: 'closed', label: 'Closed', short: 'Closed' },
]
/** In-between states sit with the group they are heading into or leaving, with a small note. */
export const STATUS_NOTE = { pending_entry: 'Entering', closing: 'Closing', rejected: 'Rejected', expired: 'Expired' }

/** The group an idea is drawn in: the shared rule (data/derive.js), where a rejected or expired idea is drawn with the closed ones. */
export function groupOf(status) {
  const g = sharedGroupOf(status)
  return g === 'ended' ? 'closed' : g
}
/** Rejected or expired: the idea never traded, so it is not counted as closed. */
export const isEnded = (status) => sharedGroupOf(status) === 'ended'

export const toDate = (v) => {
  if (!v) return null
  const d = new Date(typeof v === 'string' && v.length === 10 ? `${v}T12:00:00Z` : v)
  return Number.isFinite(d.getTime()) ? d : null
}

/** The New York market day of an idea's moment (created, opened, closed, updated) or of a calendar date: '20 Nov', '–' when unknown.
    Hunting runs on the New York market (judge times in ET, days held in sessions, deadlines in market days), so its days are New York days. */
export const nyDay = (v) => { const d = toDate(v); return d ? localDay(d, ET) : '–' }

/** NYSE sessions after `from`'s US date, up to and including `to`'s US date (the "days held" the score also counts). */
export function marketDaysBetween(from, to) {
  const a = toDate(from), b = toDate(to)
  if (!a || !b || b < a) return null
  const s = localTime(a, ET), e = localTime(b, ET)
  let n = 0
  for (let t = Date.UTC(s.y, s.mo - 1, s.d) + DAY, end = Date.UTC(e.y, e.mo - 1, e.d); t <= end; t += DAY) {
    const d = new Date(t)
    if (NYC.sessions(d.getUTCDay(), d.toISOString().slice(0, 10)).length) n++
  }
  return n
}

/** Whole calendar days from now's US date to a YYYY-MM-DD date (negative once passed). */
export function daysUntil(iso, now) {
  if (!iso || !now) return null
  const e = localTime(now, ET)
  const [y, m, d] = String(iso).slice(0, 10).split('-').map(Number)
  if (!y || !m || !d) return null
  return Math.round((Date.UTC(y, m - 1, d) - Date.UTC(e.y, e.mo - 1, e.d)) / DAY)
}

/** The figures a card and the drawer show, for any status. Score fields are fractions; *_pct fields are already %. */
export function ideaFigures(t, now) {
  const group = groupOf(t?.status)
  const sc = t?.score
  if (group === 'closed') {
    const r = finiteNumber(sc?.return), b = finiteNumber(sc?.benchmark_return), x = finiteNumber(sc?.excess)
    return {
      group,
      result: r == null ? null : r * 100,
      bench: b == null ? null : b * 100,
      rel: x == null ? null : x * 100,
      days: finiteNumber(sc?.days_held) ?? marketDaysBetween(t?.opened_at, t?.closed_at),
      happened: typeof sc?.scenario_happened === 'boolean' ? sc.scenario_happened : null,
    }
  }
  if (group === 'open') {
    return {
      group,
      result: finiteNumber(t?.marked_return_pct),
      bench: finiteNumber(t?.benchmark_return_pct),
      rel: finiteNumber(t?.relative_pts),
      days: t?.opened_at ? marketDaysBetween(t.opened_at, now) : null,
      left: daysUntil(t?.proposal?.deadline, now),
    }
  }
  return { group, left: daysUntil(t?.proposal?.deadline, now), days: null }
}

export function groupTheses(list) {
  const g = { waiting: [], open: [], closed: [], ended: [] }
  for (const t of list ?? []) g[sharedGroupOf(t.status)].push(t)
  const at = (t) => toDate(t.closed_at ?? t.opened_at ?? t.created_at)?.getTime() ?? 0
  g.waiting.sort((a, b) => (toDate(a.proposal?.deadline)?.getTime() ?? 0) - (toDate(b.proposal?.deadline)?.getTime() ?? 0))
  g.open.sort((a, b) => at(b) - at(a))
  g.closed.sort((a, b) => at(b) - at(a))
  g.ended.sort((a, b) => at(b) - at(a))
  return g
}

/** Board order: waiting, open, closed (the drawer's previous/next follow it). */
export const boardOrder = (g) => [...g.waiting, ...g.open, ...g.closed, ...g.ended]

/* ---------------- AI judge ---------------- */

/** Plain words for a judge run: { tone, word, sub, effects[] }. */
export function judgeRunState(run) {
  if (!run) return null
  if (run.ok) return { tone: 'up', word: 'OK', sub: null, effects: [] }
  const e = String(run.error ?? '')
  const m = e.match(/timed out after (\d+)\s*seconds?/i)
  const effects = []
  if (/no new (proposal|idea|thesis)/i.test(e)) effects.push('No new idea')
  if (/exit checks/i.test(e)) effects.push('Open ideas keep exit checks')
  if (m) return { tone: 'warn', word: 'Timed out', sub: `after ${m[1]} seconds`, effects }
  if (/timed out/i.test(e)) return { tone: 'warn', word: 'Timed out', sub: null, effects }
  const first = e.split(/(?<=\.)\s+/)[0]?.replace(/\.$/, '') ?? ''
  return { tone: 'warn', word: 'Failed', sub: first ? plainWords(first) : null, effects }
}

/** Today's judge spend (US date, as the run times are in New York time) and the scheduled run slots. */
export function judgeDay(runs, now, cfg) {
  const today = localTime(now, ET)
  const list = (runs ?? []).filter((r) => toDate(r.at) && localTime(toDate(r.at), ET).iso === today.iso)
  const costs = list.map((r) => finiteNumber(r.cost_usd))
  const known = costs.filter((c) => c != null)
  const spent = list.length === 0 ? 0 : known.length ? known.reduce((a, c) => a + c, 0) : null
  const cap = finiteNumber(cfg?.daily_spend_cap_usd)
  const nowMin = today.h * 60 + today.m
  const used = new Set()
  const slots = (cfg?.run_times_et ?? []).map((time) => {
    const [h, m] = String(time).split(':').map(Number)
    const at = h * 60 + m
    const run = [...list].reverse().find((r) => {
      if (used.has(r)) return false
      const lt = localTime(toDate(r.at), ET)
      return Math.abs(lt.h * 60 + lt.m - at) <= 45
    })
    if (run) used.add(run)
    return { time, run: run ?? null, state: run ? (run.ok ? 'ok' : 'fail') : at <= nowMin ? 'none' : 'later' }
  })
  // runs outside the schedule still count against the cap; they are shown as extra segments
  const segments = [...list].reverse().map((r) => ({ id: r.id ?? r.at, cost: finiteNumber(r.cost_usd), ok: r.ok, at: toDate(r.at) }))
  return { runs: list, spent, cap, slots, segments, partial: known.length < list.length }
}

/* ---------------- Track record (from closed, scored ideas) ---------------- */

export function trackRecord(list) {
  const scored = (list ?? []).filter((t) => groupOf(t.status) === 'closed' && finiteNumber(t.score?.excess) != null)
    .sort((a, b) => (toDate(a.closed_at)?.getTime() ?? 0) - (toDate(b.closed_at)?.getTime() ?? 0))
  const rel = scored.map((t) => t.score.excess * 100)
  const ret = scored.map((t) => finiteNumber(t.score.return)).filter((v) => v != null).map((v) => v * 100)
  const mean = (a) => (a.length ? a.reduce((s, v) => s + v, 0) / a.length : null)
  const by = ['high', 'medium', 'low'].map((c) => {
    const items = scored.filter((t) => t.proposal?.conviction === c).map((t) => ({ id: t.id, title: t.proposal?.title, rel: t.score.excess * 100 }))
    return { key: c, count: items.length, beat: items.filter((i) => i.rel > 0).length, mean: mean(items.map((i) => i.rel)), items }
  })
  return {
    count: scored.length,
    beat: rel.filter((v) => v > 0).length,
    meanRel: mean(rel),
    meanResult: mean(ret),
    by,
    bars: scored.map((t) => ({ id: t.id, label: t.closed_at ? nyDay(t.closed_at) : '–', value: t.score.excess * 100, title: t.proposal?.title })),
  }
}
const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

/* ---------------- Idea events -> Timeline items ---------------- */

const VERDICT = { keep: 'Analyst: keep', trigger_not_yet: 'Analyst: no sign yet', scenario_happened: 'Analyst: sign seen', proven_wrong: 'Analyst: proven wrong', close: 'Analyst: close', exit: 'Analyst: exit', renew: 'Analyst: renew' }
const STATUS_TITLE = {
  'waiting>pending_entry': 'Sign seen', 'pending_entry>open': 'Opened', 'open>closing': 'Closing', 'closing>closed': 'Closed',
  'open>closed': 'Closed', 'waiting>closed': 'Closed', 'waiting>expired': 'Expired', 'waiting>rejected': 'Rejected',
}

export function eventItems(events) {
  return [...(events ?? [])]
    .filter((e) => toDate(e.at))
    .sort((a, b) => toDate(b.at) - toDate(a.at) || (b.id ?? 0) - (a.id ?? 0))
    .map((e) => {
      const d = e.detail ?? {}
      const base = { id: e.id ?? `${e.kind}-${e.at}`, at: toDate(e.at) }
      switch (e.kind) {
        case 'created':
          return { ...base, title: 'Idea created', detail: d.status === 'waiting' ? 'Waiting for a sign' : d.status === 'pending_entry' ? 'Entry planned' : null }
        case 'review': {
          const v = d.verdict
          const tone = v === 'proven_wrong' ? 'down' : undefined
          return { ...base, title: VERDICT[v] ?? `Analyst: ${String(v ?? 'review').replace(/_/g, ' ')}`, detail: d.reason ?? null, tone }
        }
        case 'status': {
          const k = `${d.from}>${d.to}`
          return { ...base, title: STATUS_TITLE[k] ?? `Now ${String(d.to ?? '').replace(/_/g, ' ')}`, detail: d.reason ?? null }
        }
        case 'entry_plan': {
          const orders = (d.orders ?? []).map((o) => `${o.side === 'sell' ? 'sell' : 'buy'} ${qty(o.shares)} ${o.symbol}`)
          return { ...base, title: 'Entry plan', detail: orders.length ? orders.join(' · ') : null }
        }
        case 'fill': {
          const sell = d.side === 'sell'
          const fee = finiteNumber(d.fees)
          return { ...base, title: `${sell ? 'Sold' : 'Bought'} ${qty(d.shares)} ${d.symbol ?? ''} at ${price(d.average_price)}`, detail: fee != null ? `fee $${fee.toFixed(2)}` : null }
        }
        case 'score': {
          const x = finiteNumber(d.excess)
          return {
            ...base, title: 'Finished', tone: x == null ? undefined : x > 0 ? 'up' : 'down',
            detail: `result ${pct(finiteNumber(d.return) == null ? null : d.return * 100, 1)} · S&P 500 ${pct(finiteNumber(d.benchmark_return) == null ? null : d.benchmark_return * 100, 1)} · ${pts(x == null ? null : x * 100, 1)}`,
          }
        }
        default:
          return { ...base, title: plainWords(String(e.kind ?? 'Event').replace(/_/g, ' ')), detail: null }
      }
    })
    // the idea's colour for every event; a tone (score, proven wrong) replaces it (the Timeline's strategy colour would override the tone)
    .map((it) => (it.tone ? it : { ...it, strategy: 'hunt' }))
}

/* ---------------- Missed this week ---------------- */

export function whyNot(code) {
  const r = reasonOf(code)
  return { key: r.key, label: r.label, reason: r.detail }
}

/* ---------------- Strategy history -> hero horizon ---------------- */

/** Value and benchmark (rebased to the strategy's first value) on one scale. Missing days stay null (the line breaks). */
export function horizonSeries(points) {
  const pts0 = points ?? []
  const base = pts0.find((p) => finiteNumber(p.value) != null && finiteNumber(p.benchmark_index) > 0)
  return pts0.map((p) => {
    const v = finiteNumber(p.value), bi = finiteNumber(p.benchmark_index)
    return { date: p.date, value: v, bench: base && bi != null ? (base.value * bi) / base.benchmark_index : null }
  })
}

/** New York clock time of a judge run, "16:15 ET". The schedule is in New York time, so every judge time reads in it. */
export function etClock(v) {
  const t = toDate(v)
  if (!t) return '–'
  const l = localTime(t, ET)
  return `${String(l.h).padStart(2, '0')}:${String(l.m).padStart(2, '0')} ET`
}
/** "Today 16:15 ET", "Yesterday 10:15 ET", or "20 Nov" (New York dates). */
export function etWhen(v, now) {
  const t = toDate(v), n = toDate(now)
  if (!t || !n) return '–'
  const a = localTime(t, ET), b = localTime(n, ET)
  const days = Math.round((Date.UTC(b.y, b.mo - 1, b.d) - Date.UTC(a.y, a.mo - 1, a.d)) / DAY)
  if (days === 0) return `Today ${etClock(t)}`
  if (days === 1) return `Yesterday ${etClock(t)}`
  return `${a.d} ${MON[a.mo - 1]} ${etClock(t)}`
}
