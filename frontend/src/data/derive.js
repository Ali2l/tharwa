// Pure derivations shared by every page. They work only on API-shaped data (never reshape the source) and never throw on
// empty or null input: a missing number becomes null, an empty list becomes [], and the page shows an honest empty state.
// Owned by the foundation. Pages import from here instead of copying (so the plain-words rule cannot be missed).
import { finiteNumber } from '../utils/format.js'
import { MARKETS, localTime } from '../design/markets.js'
import { pausedLabel } from './strategies.js'

/** Words the owner sees. API field names keep their names; the UI says "strategy" and "idea". */
export function plainWords(text) {
  return String(text ?? '')
    .replace(/\bsleeves\b/gi, 'strategies')
    .replace(/\bsleeve\b/gi, 'strategy')
    .replace(/^Thesis (.+?) (opened|closed|rejected|triggered)\b/, (_, t, v) => `Idea “${t}” ${v}`)
    .replace(/\btheses\b/gi, 'ideas')
    .replace(/\bthesis\b/gi, 'idea')
    .replace(/\bAI judge\b/gi, 'the analyst')
    .replace(/\bjudge\b/gi, 'analyst')
    .replace(/\bconviction\b/gi, 'confidence')
    .replace(/\bdrawdown\b/gi, 'drop from the high')
    .replace(/\bbenchmark\b/gi, 'comparison')
    .replace(/\buniverse\b/gi, 'list')
    .replace(/\bmomentum\b/gi, '12-month trend')
    .replace(/\btrigger\b/gi, 'sign')
}

/** Rows for ProChart: each series indexed to 100 at the first point ALL of them are present; drop from peak; spread vs benchmark.
    A series with no value anywhere (a strategy that is off, or the benchmark in the intraday series) is left out of that rule and
    stays null, so it never blanks the others. Takes daily points or the time-stamped points of `valueSeries` (rows then carry
    `time` and `at` as well, which ProChart uses as the x). Returns [] when there is no usable base point, so callers show an empty state. */
export function performanceRows(points) {
  if (!Array.isArray(points) || !points.length) return []
  const keyOf = { portfolio: (p) => p.total, bench: (p) => p.benchmark_value, hold: (p) => p.sleeves?.hold, hunt: (p) => p.sleeves?.hunt, crypto: (p) => p.sleeves?.crypto }
  const keys = Object.keys(keyOf).filter((k) => points.some((p) => finiteNumber(keyOf[k](p)) > 0))
  if (!keys.includes('portfolio')) return []
  const first = points.find((p) => keys.every((k) => finiteNumber(keyOf[k](p)) > 0))
  if (!first) return []
  const base = {}
  for (const k of keys) base[k] = finiteNumber(keyOf[k](first))
  let peak = -Infinity
  return points.map((p) => {
    const row = { date: p.date, isIndexBase: p === first }
    if (p.time != null) { row.time = p.time; row.at = p.at }
    for (const k of Object.keys(keyOf)) { const v = finiteNumber(keyOf[k](p)); row[k] = v == null || base[k] == null ? null : (v / base[k]) * 100 }
    const total = finiteNumber(p.total)
    if (total != null) peak = Math.max(peak, total)
    row.drawdown = total == null ? null : (total / peak - 1) * 100
    row.spread = row.portfolio == null || row.bench == null ? null : row.portfolio - row.bench
    return row
  })
}

/** The actual point used to index the chart rows to 100, which may follow a point missing a comparison value. */
export const indexedBasePoint = (rows) => rows?.find((r) => r.isIndexBase) ?? null

/** All chart values and indexing markers participate; identical polls give the same key. */
export function rowsKey(rows) {
  if (!rows?.length) return 'empty'
  return JSON.stringify(rows.map((r) => [r.time, r.at, r.date, r.isIndexBase, r.portfolio, r.hold, r.hunt, r.crypto, r.bench, r.drawdown, r.spread]))
}

/** Dollars gained since launch: the value minus the money it started with. The API's return since start is measured against the
    initial funded budget, so that budget is value / (1 + return / 100). Never take it from the first DAILY record: that is the
    first close (on a young bot it is today's value, and the gain would read $0). Null when either figure is missing. */
export function gainSinceStart(value, returnPct) {
  const v = finiteNumber(value), r = finiteNumber(returnPct)
  if (v == null || r == null || r <= -100) return null
  return v - v / (1 + r / 100)
}
/** The money a strategy (or the whole bot) started with: the funded budget the API's return since start is measured against,
    value / (1 + return / 100). Null when either figure is missing. */
export function startValue(value, returnPct) {
  const v = finiteNumber(value), r = finiteNumber(returnPct)
  if (v == null || r == null || r <= -100) return null
  return v / (1 + r / 100)
}

/** The moment the monthly rebalance can start: 10:00 New York time on `next_rebalance_date` (the backend waits for eastern hour >= 10,
    so this is 15:00 UTC in winter and 14:00 UTC in summer). The API gives only the date. Null when the date is missing. */
export function rebalanceAt(iso) {
  if (typeof iso !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(iso)) return null
  for (const utcHour of [14, 15]) {
    const d = new Date(`${iso}T${utcHour}:00:00Z`)
    if (Number.isFinite(d.getTime()) && localTime(d, 'America/New_York').h === 10) return d
  }
  const d = new Date(`${iso}T15:00:00Z`)
  return Number.isFinite(d.getTime()) ? d : null
}

/** When Hold's rebalance really happens, as { at, state, since }: 'upcoming' (the scheduled moment is still ahead), 'now' (overdue and the market is open:
    the bot can act any minute) or 'overdue' (the API keeps an unfinished rebalance on its past date; `at` is then the next session's 10:00 New York).
    `since` is the overdue scheduled date. Null when the date is missing. */
export function rebalanceWhen(iso, now) {
  const due = rebalanceAt(iso)
  if (!due) return null
  if (due.getTime() > now.getTime()) return { at: due, state: 'upcoming', since: null }
  const nyc = MARKETS.find((m) => m.id === 'nyc')
  const t = localTime(now, 'America/New_York')
  for (let n = 0; n < 10; n++) {
    const day = new Date(Date.UTC(t.y, t.mo - 1, t.d + n))
    const dayIso = day.toISOString().slice(0, 10)
    const open = nyc.sessions(day.getUTCDay(), dayIso).find((s) => s[2] === 'open')
    if (!open) continue
    const start = rebalanceAt(dayIso)
    if (n === 0) {
      const nowMin = t.h * 60 + t.m
      if (nowMin >= 600 && nowMin < open[1]) return { at: now, state: 'now', since: iso }
      if (nowMin >= open[1]) continue
    }
    if (start && start.getTime() > now.getTime()) return { at: start, state: 'overdue', since: iso }
  }
  return { at: due, state: 'now', since: iso }
}

/** The latest one-day change of a strategy value from the last two recorded daily values: { change, pct, date } or null.
    Daily points only: time-stamped (intraday) points are ignored, so two 5-minute bars never pass for a day. From day one use
    `dayMove` (data/series.js), which also knows the launch day. */
export function dayChange(points) {
  const rec = (points ?? []).filter((p) => p?.time == null && finiteNumber(p.value) != null)
  if (rec.length < 2) return null
  const a = rec.at(-2).value, b = rec.at(-1).value
  return { change: b - a, pct: a > 0 ? (b / a - 1) * 100 : null, date: rec.at(-1).date }
}

/** Ideas: waiting | open (also entering and closing) | closed (traded and finished) | ended (rejected or expired: never traded). One rule for every page. */
export function groupOf(status) {
  if (status === 'waiting') return 'waiting'
  if (status === 'open' || status === 'pending_entry' || status === 'closing') return 'open'
  if (status === 'rejected' || status === 'expired') return 'ended'
  return 'closed'
}

/** a - b, or null when either is not a real number (null must never read as 0). */
export function minus(a, b) {
  const x = finiteNumber(a), y = finiteNumber(b)
  return x == null || y == null ? null : x - y
}
/** a / b * 100, or null. */
export function percentOf(a, b) {
  const x = finiteNumber(a), y = finiteNumber(b)
  return x == null || y == null || y === 0 ? null : (x / y) * 100
}

// Sector grouping is not in the API: an approximate static lookup (the 25 current Hold names and the likeliest newcomers).
const SECTOR_OF = {
  NVDA: 'Chips', AVGO: 'Chips', TSM: 'Chips', AMD: 'Chips', AMAT: 'Chips', LRCX: 'Chips', QCOM: 'Chips', TXN: 'Chips', KLAC: 'Chips', ASML: 'Chips',
  MSFT: 'Software', ADBE: 'Software', CRM: 'Software', NOW: 'Software', INTU: 'Software', ORCL: 'Software', PANW: 'Software',
  AAPL: 'Platforms', GOOGL: 'Platforms', CSCO: 'Platforms', LLY: 'Health', ISRG: 'Health', UNP: 'Industry', LIN: 'Industry',
  // shops and household brands (TJX is a retailer: it was filed under Industry before the real holdings showed it)
  TJX: 'Consumer', HD: 'Consumer', LOW: 'Consumer', TSLA: 'Consumer', PG: 'Consumer', PEP: 'Consumer',
  EQIX: 'Real estate', WELL: 'Real estate',
  // other names from the 60-stock list that can enter at a rebalance
  MU: 'Chips', MCHP: 'Chips', SNPS: 'Software', CDNS: 'Software', CRWD: 'Software', FTNT: 'Software', TEAM: 'Software', DDOG: 'Software', NET: 'Software', ZS: 'Software', WDAY: 'Software',
  SHOP: 'Platforms', MELI: 'Platforms', UBER: 'Platforms', ANET: 'Platforms',
  // the real 60-stock ranking (Nov 2026): memory and storage sit with the chips; existing entries above are unchanged
  ADI: 'Chips', MRVL: 'Chips', SNDK: 'Chips', STX: 'Chips',
  ACN: 'Software', IBM: 'Software', BKNG: 'Platforms',
  ABBV: 'Health', ABT: 'Health', DHR: 'Health', GILD: 'Health', JNJ: 'Health', MCK: 'Health', MDT: 'Health', MRK: 'Health', REGN: 'Health', SYK: 'Health', TMO: 'Health', VRTX: 'Health',
  CSX: 'Industry', GEV: 'Industry', MMM: 'Industry', PWR: 'Industry', WM: 'Industry',
  COP: 'Energy', XOM: 'Energy', NEM: 'Materials',
}
// 'Other' catches any stock the lookup does not know, so a new holding is never dropped from the map (an empty group is not drawn)
export const SECTOR_ORDER = ['Chips', 'Software', 'Platforms', 'Health', 'Industry', 'Consumer', 'Energy', 'Materials', 'Real estate', 'Other']
export const sectorOf = (sym) => SECTOR_OF[sym] ?? 'Other'

/** The unique stock symbols in a thesis's active scenario. */
export function picksOf(t) {
  const scenarios = t?.proposal?.scenarios ?? []
  const sc = scenarios.find((s) => s.name === t?.active_scenario) ?? scenarios[0]
  return [...new Set((sc?.picks ?? []).map((p) => p.symbol))]
}

/** Every stock the idea names. Waiting ideas have no active scenario yet, so all scenarios count. */
export function picksFor(t) {
  if (t?.active_scenario) return picksOf(t)
  const all = (t?.proposal?.scenarios ?? []).flatMap((s) => (s.picks ?? []).map((p) => p.symbol))
  return [...new Set(all.filter(Boolean))]
}

const WHO = { hold: 'Hold', hunt: 'Hunting', crypto: 'Crypto' }
/** One sentence per activity row. Pause, resume and launch rows are built from their kind and reason (never the program's own text). */
function wireText(a) {
  const who = a.sleeve ? WHO[a.sleeve] ?? plainWords(a.sleeve) : 'Bot'
  if (a.kind === 'paused') { const l = pausedLabel(a.detail?.reason ?? null); return `${who} ${l.charAt(0).toLowerCase()}${l.slice(1)}` }
  if (a.kind === 'resumed') return `${who} resumed`
  if (a.kind === 'launch') return 'Bot launched'
  return plainWords(a.text)
}

/** API activity -> Wire items (plain words, jargon-free). Pass the raw `getActivity` list. */
export function toWireItems(list) {
  return (list ?? []).map((a, i) => {
    let detail
    const rep = a.detail?.report
    if (a.kind === 'daily_run' && rep) {
      const parts = [...(rep.buys ?? []).map((b) => `bought ${b.quantity} ${b.symbol.split('/')[0]}`), ...(rep.sells ?? []).map((b) => `sold ${b.quantity} ${b.symbol.split('/')[0]}`)]
      if (parts.length) detail = parts.join(' · ')
    }
    return { id: `${a.at}-${i}`, at: new Date(a.at), strategy: a.sleeve ?? 'bot', kind: a.kind, text: wireText(a), detail }
  })
}

/** The latest AI judge run, as a Wire item when it failed (so the owner's first question has an answer). */
export function judgeFailureItem(runs) {
  const r = (runs ?? [])[0]
  if (!r || r.ok) return null
  const timedOut = /timed out/i.test(r.error ?? '')
  return { id: `judge-${r.id ?? r.at}`, at: new Date(r.at), strategy: 'hunt', kind: 'rejected', tone: 'warn', text: timedOut ? 'The analyst’s run timed out' : 'The analyst’s run failed', detail: 'Open ideas keep their normal exit checks' }
}
/** Short state for the judge: { tone, label, at } from the latest run. */
export function judgeState(runs) {
  const r = (runs ?? [])[0]
  if (!r) return null
  return r.ok ? { tone: 'up', label: 'The analyst is fine', at: new Date(r.at) } : { tone: 'warn', label: /timed out/i.test(r.error ?? '') ? 'The analyst timed out' : 'The analyst failed', at: new Date(r.at) }
}

/** "45m ago", "3h ago", "2d ago" between two Dates. */
export function ago(d, now) {
  const s = Math.max(0, Math.floor((now.getTime() - d.getTime()) / 1000))
  if (s < 60) return 'just now'
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m ago`
  const h = Math.floor(m / 60)
  if (h < 48) return `${h}h ago`
  return `${Math.floor(h / 24)}d ago`
}

/* ---- Why a big move was not held (weekly report why_not): one label and one tone, used by Hunting and Reports ---- */
export const REASONS = {
  held: { label: 'Owned', tone: 'held' },
  waiting: { label: 'Idea waiting', tone: 'waiting' },
  rejected: { label: 'Idea rejected', tone: 'rejected' },
  seen: { label: 'Looked at, no idea written', tone: 'seen' },
  unseen: { label: 'Never looked at', tone: 'unseen' },
}
/** API why_not ("held" | "thesis_waiting" | "rejected:<reason>" | "seen_not_chosen" | "not_seen") -> { key, label, detail } */
export function reasonOf(whyNot) {
  const w = String(whyNot ?? '')
  if (w === 'held') return { key: 'held', ...REASONS.held, detail: null }
  if (w === 'thesis_waiting') return { key: 'waiting', ...REASONS.waiting, detail: null }
  if (w.startsWith('rejected')) {
    const raw = w.slice('rejected'.length).replace(/^:\s*/, '').trim()
    const detail = !raw || /^reason unavailable$/i.test(raw) ? null : plainWords(raw)
    return { key: 'rejected', ...REASONS.rejected, detail }
  }
  if (w === 'seen_not_chosen') return { key: 'seen', ...REASONS.seen, detail: null }
  if (w === 'not_seen') return { key: 'unseen', ...REASONS.unseen, detail: null }
  // an unknown future value: show its words, never an internal code
  const label = w ? plainWords(w.replace(/[_:]+/g, ' ').trim()) : '–'
  return { key: 'other', label: label.charAt(0).toUpperCase() + label.slice(1), tone: 'other', detail: null }
}

