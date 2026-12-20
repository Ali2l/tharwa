// Pure logic for the owner console pages: Today, Needs you, Decisions, backups. No React, no network.
import { plainWords } from './derive.js'
import { dayMonth, hhmm, localDate, localDay } from '../utils/figures.js'
import { finiteNumber, parseDate } from '../utils/format.js'

/* ---------------------------------------------------------------- dates */

/** '2026-11-25' plus or minus days, as a calendar date (no time zone involved). */
export function shiftDate(iso, days) {
  const d = new Date(`${iso}T12:00:00Z`)
  d.setUTCDate(d.getUTCDate() + days)
  return d.toISOString().slice(0, 10)
}
/** 'Tuesday 25 Nov' for a calendar date. */
export function longDate(iso) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(String(iso ?? ''))) return '–'
  const weekday = new Intl.DateTimeFormat('en-GB', { weekday: 'long', timeZone: 'UTC' }).format(new Date(`${iso}T12:00:00Z`))
  return `${weekday} ${dayMonth(iso)}`
}
/** 'today 03:31', 'yesterday 23:10' or '20 Nov 03:31' in the viewer's local time. */
export function whenWords(at, now, tz) {
  const a = localDate(at, tz), b = localDate(now, tz)
  if (!a || !b) return '–'
  const days = Math.round((Date.parse(`${b}T12:00:00Z`) - Date.parse(`${a}T12:00:00Z`)) / 86_400_000)
  const time = hhmm(at, tz)
  return days === 0 ? `today ${time}` : days === 1 ? `yesterday ${time}` : `${localDay(at, tz)} ${time}`
}
/** 'Today', 'Yesterday' or '25 Nov' for a local calendar date compared with today's local date. */
export function dayHeading(iso, todayIso) {
  if (!iso) return '–'
  if (iso === todayIso) return 'Today'
  if (todayIso && iso === shiftDate(todayIso, -1)) return 'Yesterday'
  return dayMonth(iso)
}
/** Plain age: 'just now', '5 minutes ago', '2 hours ago', '3 days ago'. */
export function agoWords(at, now) {
  const a = parseDate(at), b = parseDate(now)
  if (!a || !b) return null
  const s = Math.max(0, Math.floor((b.getTime() - a.getTime()) / 1000))
  const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'} ago`
  if (s < 60) return 'just now'
  const m = Math.floor(s / 60)
  if (m < 60) return plural(m, 'minute')
  const h = Math.floor(m / 60)
  if (h < 48) return plural(h, 'hour')
  return plural(Math.floor(h / 24), 'day')
}
export const askedText = (at, now) => { const w = agoWords(at, now); return w ? `asked ${w}` : '' }

/* ---------------------------------------------------------------- Today */

const NOTES = {
  no_close_yet: (isToday) => (isToday ? 'Today’s closing value is not saved yet.' : 'That day’s closing value was not saved.'),
  prices_unavailable: () => 'Prices could not be loaded.',
}
/** A plain sentence for the API's short reason code (null when there is none). */
export function valueNote(code, isToday = true) {
  if (!code) return null
  return (NOTES[code] ?? (() => 'Some values are not known yet.'))(isToday)
}

/** What the hero shows as its big number: the day's change, else the day's end value, else the money it started with.
    { kind: 'change'|'end'|'start'|'none', value, pct, note } */
export function heroFigure(summary, isToday = true) {
  const s = summary ?? {}
  const note = valueNote(s.value_note, isToday)
  const change = finiteNumber(s.change)
  if (change != null) return { kind: 'change', value: change, pct: finiteNumber(s.change_pct), note }
  const end = finiteNumber(s.value_end)
  if (end != null) return { kind: 'end', value: end, pct: null, note }
  const start = finiteNumber(s.value_start)
  if (start != null) return { kind: 'start', value: start, pct: null, note }
  return { kind: 'none', value: null, pct: null, note }
}

/** One strategy tile: the figure to show and which words go with it. Hunting is 'hunt' in the design tokens. */
const KEY = { hold: 'hold', hunting: 'hunt', hunt: 'hunt', crypto: 'crypto' }
export const strategyKey = (name) => KEY[name] ?? null
export function strategyCard(row, isToday = true) {
  const end = finiteNumber(row?.value_end)
  const start = finiteNumber(row?.value_start)
  const known = end != null
  return {
    key: strategyKey(row?.strategy),
    state: row?.state ?? 'off',
    value: known ? end : start,
    valueLabel: known ? (isToday ? 'Value now' : 'Value at day end') : start != null ? (row?.start_is_launch ? 'Started with' : 'Value at day start') : 'Value',
    change: finiteNumber(row?.change),
    changePct: finiteNumber(row?.change_pct),
    note: valueNote(row?.value_note, isToday),
  }
}

/** The look of each timeline kind. Severity decides the colour; the kind decides the picture. */
export const KINDS = {
  trade: { glyph: 'trade', label: 'Trade' }, job: { glyph: 'job', label: 'Job' }, problem: { glyph: 'problem', label: 'Problem' },
  fixed: { glyph: 'fixed', label: 'Fixed' }, pause: { glyph: 'pause', label: 'Paused' }, resume: { glyph: 'resume', label: 'Resumed' },
  request: { glyph: 'request', label: 'Needs you' }, decision: { glyph: 'decision', label: 'Decision' }, start: { glyph: 'start', label: 'Started' }, stop: { glyph: 'stop', label: 'Stopped' },
}
const SEVERITY_TONE = { info: 'info', good: 'up', warn: 'warn', alarm: 'down' }
export const TAGS = {
  hold: { key: 'hold', label: 'Hold' }, hunting: { key: 'hunt', label: 'Hunting' }, crypto: { key: 'crypto', label: 'Crypto' },
  system: { key: 'system', label: 'System' }, money: { key: 'money', label: 'Money' },
}

/** "What. Why: x. Evidence: y." -> parts. The decision detail the API builds has the lines `Why:` and `Evidence:`. */
export function splitDetail(detail) {
  const text = String(detail ?? '').trim()
  if (!text) return { lead: '', why: null, evidence: null }
  const out = { lead: [], why: null, evidence: null }
  let at = 'lead'
  for (const line of text.split(/\r?\n/)) {
    const m = /^(Why|Evidence):\s*(.*)$/.exec(line.trim())
    if (m) { at = m[1].toLowerCase(); out[at] = m[2]; continue }
    if (at === 'lead') out.lead.push(line.trim())
    else out[at] = `${out[at]} ${line.trim()}`.trim()
  }
  return { lead: out.lead.filter(Boolean).join('\n'), why: out.why || null, evidence: out.evidence || null }
}

/** The API's timeline items (newest first) as rows the page draws. Order is kept; a bad time is dropped. */
export function timelineItems(items) {
  const list = Array.isArray(items) ? items : []
  const out = []
  list.forEach((it, i) => {
    const at = parseDate(it?.at)
    if (!at) return
    const kind = KINDS[it.kind] ? it.kind : 'job'
    const title = plainWords(it.kind === 'request' ? String(it.title ?? '').replace(/^Needs you:\s*/i, '') : it.title)
    out.push({
      id: `${it.at}|${kind}|${i}`, at, kind, glyph: KINDS[kind].glyph, kindLabel: KINDS[kind].label,
      tone: SEVERITY_TONE[it.severity] ?? 'info', tag: TAGS[it.strategy] ?? null, title, parts: splitDetail(plainWords(it.detail)),
      expandable: Boolean(String(it.detail ?? '').trim()),
    })
  })
  return out
}

/** The counters under the hero. */
export function counters(summary) {
  const s = summary ?? {}
  const n = (v) => (finiteNumber(v) == null ? null : Math.round(v))
  return { orders: n(s.orders), jobsRan: n(s.jobs_ran), jobsFailed: n(s.jobs_failed), opened: n(s.problems_opened), fixed: n(s.problems_fixed) }
}

/* ---------------------------------------------------------------- Needs you */

const isUrgent = (r) => String(r?.urgency ?? '').toLowerCase() === 'urgent'
/** Open requests first (urgent on top, then the newest), then what is done or cancelled (latest first). */
export function splitRequests(rows) {
  const list = Array.isArray(rows) ? rows.filter((r) => r && r.id != null) : []
  const t = (r) => parseDate(r.created_at)?.getTime() ?? 0
  const open = list.filter((r) => r.status === 'open').sort((a, b) => isUrgent(b) - isUrgent(a) || t(b) - t(a))
  const closed = list.filter((r) => r.status !== 'open').sort((a, b) => (parseDate(b.done_at)?.getTime() ?? t(b)) - (parseDate(a.done_at)?.getTime() ?? t(a)))
  return { open, closed, urgent: open.filter(isUrgent).length }
}
export { isUrgent }
export function stripText(open) {
  const n = open?.length ?? 0
  return n === 0 ? null : `${n} ${n === 1 ? 'thing needs' : 'things need'} you`
}
const VIA = { dashboard: 'from the dashboard', telegram: 'by message', operator: 'by the operator', auto: 'on its own, the problem went away' }
export const doneVia = (via) => VIA[via] ?? ''

/* ---------------------------------------------------------------- Decisions */

/** Newest first, grouped by the viewer's local day. Rows with an unreadable time are kept under their own heading. */
export function groupDecisionsByDay(rows, tz) {
  const list = (Array.isArray(rows) ? rows : []).filter((r) => r && r.id != null).sort((a, b) => b.id - a.id)
  const groups = new Map()
  for (const r of list) {
    const day = localDate(r.at, tz) ?? 'unknown'
    if (!groups.has(day)) groups.set(day, [])
    groups.get(day).push(r)
  }
  return [...groups].map(([date, items]) => ({ date, items }))
}
export const DECISION_AREAS = [
  { value: 'all', label: 'All' }, { value: 'hold', label: 'Hold' }, { value: 'hunting', label: 'Hunting' },
  { value: 'crypto', label: 'Crypto' }, { value: 'system', label: 'System' }, { value: 'money', label: 'Money' },
]
export const filterDecisions = (rows, area) => (area && area !== 'all' ? rows.filter((r) => r.area === area) : rows)
/** Older pages are added under the first one; a repeated id is kept once (the newest copy wins). */
export function mergeDecisions(first, older) {
  const seen = new Map()
  for (const r of [...(older ?? []), ...(first ?? [])]) if (r?.id != null) seen.set(r.id, r)
  return [...seen.values()].sort((a, b) => b.id - a.id)
}

/* ---------------------------------------------------------------- Backups */

export const BACKUP_STALE_MS = 48 * 3_600_000
/** The System page's backup line. tone 'ok' | 'warn'. */
export function backupStatus(backup, now, tz) {
  const where = backup?.location === 'mirror' ? 'Kept on this computer' : 'Kept on the bot’s computer'
  if (!backup) return { tone: 'warn', head: 'Backup status unknown', sub: '', where: '' }
  const at = parseDate(backup.last_at)
  const count = finiteNumber(backup.count) ?? 0
  if (backup.last_error) return { tone: 'warn', head: 'The last backup failed', sub: String(backup.last_error), where }
  if (!at) return { tone: 'warn', head: 'No backup yet', sub: 'The bot saves one copy of its records every day.', where }
  const age = parseDate(now) ? parseDate(now).getTime() - at.getTime() : 0
  const head = `Last backup: ${whenWords(at, now, tz)}, ${count} kept`
  return age > BACKUP_STALE_MS ? { tone: 'warn', head, sub: 'That is more than two days ago.', where } : { tone: 'ok', head, sub: '', where }
}

/* ---------------------------------------------------------------- Daily checks */

/** "Written by the daily review" (the bot's own morning review) or "Written by the operator" (a person). Unknown or missing: the operator. */
export const noteAuthorLabel = (author) => (author === 'auto' ? 'Written by the daily review' : 'Written by the operator')

/** The seven morning checks as the page draws them: failed first, then passed, then those that did not apply (each group in the API's order).
    `state` is 'none' when checks are not written yet (null or not a list). The summary counts only the checks that applied. */
export function checksModel(checks) {
  if (!Array.isArray(checks) || !checks.length) return { state: 'none', items: [], failed: [], passed: [], skipped: [], applicable: 0, summary: '', tone: 'none' }
  const items = checks.filter((c) => c && c.key).map((c) => ({
    key: c.key, title: plainWords(c.ok === false ? c.title_failed ?? c.title : c.title), detail: plainWords(c.detail ?? ''), ok: c.ok === true ? true : c.ok === false ? false : null,
  }))
  const failed = items.filter((c) => c.ok === false), passed = items.filter((c) => c.ok === true), skipped = items.filter((c) => c.ok === null)
  const applicable = failed.length + passed.length
  const summary = applicable === 0 ? 'No check applied that day' : `${passed.length} of ${applicable} ${applicable === 1 ? 'check' : 'checks'} passed`
  return { state: 'ready', items: [...failed, ...passed, ...skipped], failed, passed, skipped, applicable, summary, tone: failed.length ? 'bad' : applicable ? 'good' : 'none' }
}
