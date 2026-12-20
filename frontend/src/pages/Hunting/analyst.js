// Pure logic for the analyst section of the Hunting page: what a run says in plain words, its facts, and when the next run is (in the viewer's time).
import { MARKETS, localTime } from '../../design/markets.js'
import { dayMonth, hhmm, localDate, relDay } from '../../utils/figures.js'
import { finiteNumber, parseDate } from '../../utils/format.js'
import { firstSentence } from '../../data/markdown.js'

const NYC = MARKETS.find((m) => m.id === 'nyc')
const ET = NYC.tz
const WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']

/* ---------------------------------------------------------------- one run */

const ERROR_WORDS = {
  credit: 'The AI account is out of credit.',
  key: 'The AI key was refused.',
  temporary: 'The AI service had a temporary problem. The next run tries again.',
  other: 'The run stopped with an error.',
}
/** Plain status of a run: { tone, word, reason }. A failed run gets one plain sentence from `error_class`, never the raw error text. */
export function runStatus(run) {
  if (!run) return null
  if (run.ok) return { tone: 'up', word: 'Done', reason: null }
  const cls = run.error_class
  if (ERROR_WORDS[cls]) return { tone: 'warn', word: 'Failed', reason: ERROR_WORDS[cls] }
  if (/timed out/i.test(String(run.error ?? ''))) return { tone: 'warn', word: 'Timed out', reason: 'The run took too long and was stopped.' }
  return { tone: 'warn', word: 'Failed', reason: ERROR_WORDS.other }
}

/** The number of web searches, from the new field or the old usage block; null when it is not there (then no phrase is shown). */
export function searchesOf(run) {
  const v = finiteNumber(run?.web_searches) ?? finiteNumber(run?.usage?.web_search_requests) ?? finiteNumber(run?.usage?.web_searches)
  return v == null ? null : v
}
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`

/** "2 min 11 s", "45 s". */
export function durationWords(sec) {
  const s = finiteNumber(sec)
  if (s == null || s < 0) return null
  const r = Math.round(s)
  return r < 60 ? `${r} s` : `${Math.floor(r / 60)} min${r % 60 ? ` ${r % 60} s` : ''}`
}

/** The facts line of a run, each part only when known: ["2 min 11 s", "$0.75", "8 searches", "Wrote 2 ideas, opened 2"]. */
export function runFacts(run, money) {
  if (!run) return []
  const out = []
  const d = durationWords(run.duration_seconds)
  if (d) out.push(d)
  if (finiteNumber(run.cost_usd) != null) out.push(money(run.cost_usd, 2))
  const s = searchesOf(run)
  if (s != null) out.push(plural(s, 'search', 'searches'))
  const wrote = finiteNumber(run.ideas_proposed), opened = finiteNumber(run.ideas_opened)
  if (wrote != null) out.push(`Wrote ${plural(wrote, 'idea', 'ideas')}${opened != null ? `, opened ${opened}` : ''}`)
  return out
}

export const MOOD = {
  calm: { label: 'A calm market', tone: 'up' },
  mixed: { label: 'A mixed market', tone: 'warn' },
  nervous: { label: 'A nervous market', tone: 'down' },
}
export const STANCE = { candidate: { label: 'Candidate', tone: 'hunt' }, watch: { label: 'Watching', tone: 'neutral' }, avoid: { label: 'Avoiding', tone: 'down' } }

const symbols = (list) => (Array.isArray(list) ? list : []).map((s) => (typeof s === 'string' ? { symbol: s, listed: true } : { symbol: String(s?.symbol ?? ''), listed: s?.listed !== false })).filter((s) => s.symbol)
const text = (v) => String(v ?? '').trim()

/** The structured briefing as the page draws it, or null (an old run: only notes). */
export function briefingModel(briefing) {
  if (!briefing || typeof briefing !== 'object' || !text(briefing.headline)) return null
  const calendar = (Array.isArray(briefing.calendar) ? briefing.calendar : []).filter((c) => text(c?.event))
    .map((c) => ({ date: /^\d{4}-\d{2}-\d{2}$/.test(text(c.date)) ? text(c.date) : null, event: text(c.event), good: text(c.if_good), bad: text(c.if_bad) }))
    .sort((a, b) => (a.date ?? '9999').localeCompare(b.date ?? '9999'))
  return {
    headline: text(briefing.headline),
    mood: MOOD[briefing.mood] ? briefing.mood : null,
    moving: (Array.isArray(briefing.moving) ? briefing.moving : []).filter((m) => text(m?.why)).map((m) => ({ symbols: symbols(m.symbols), direction: m.direction === 'up' || m.direction === 'down' ? m.direction : 'flat', why: text(m.why) })),
    calendar,
    watching: (Array.isArray(briefing.watching) ? briefing.watching : []).filter((w) => text(w?.title)).map((w) => ({ title: text(w.title), symbols: symbols(w.symbols), stance: STANCE[w.stance] ? w.stance : 'watch', note: text(w.note) })),
    caveats: (Array.isArray(briefing.caveats) ? briefing.caveats : []).map(text).filter(Boolean),
  }
}

/** "Wed 2 Dec" for a calendar date. */
export function dateWords(iso) {
  if (!iso) return '–'
  const wd = WEEKDAYS[new Date(`${iso}T12:00:00Z`).getUTCDay()].slice(0, 3)
  return `${wd} ${dayMore(iso)}`
}
const dayMore = (iso) => dayMonth(iso)

/** The one clean sentence for the "Last run" card: the briefing's headline, else the first plain sentence of the notes (markers gone, cut at a sentence end). */
export function headlineOf(run) {
  const b = briefingModel(run?.briefing)
  if (b) return { text: b.headline, mood: b.mood, fromNotes: false }
  const s = firstSentence(run?.brief ?? '')
  return s ? { text: s, mood: null, fromNotes: true } : null
}

/** Newest first, ready for the list. */
export const orderedRuns = (runs) => [...(Array.isArray(runs) ? runs : [])].filter((r) => parseDate(r?.at)).sort((a, b) => parseDate(b.at) - parseDate(a.at))

/* ---------------------------------------------------------------- when the analyst runs (viewer's time) */

/** The instant of a New York clock time ("10:15") on a New York calendar date, DST included. */
export function etInstant(iso, hhmmStr) {
  const [h, m] = String(hhmmStr).split(':').map(Number)
  const [y, mo, d] = iso.split('-').map(Number)
  let t = Date.UTC(y, mo - 1, d, h, m)
  for (let i = 0; i < 2; i++) { // the first guess reads the New York clock a few hours off; move by the difference, twice for a clock change
    const l = localTime(new Date(t), ET)
    t += (Date.UTC(y, mo - 1, d, h, m) - Date.UTC(l.y, l.mo - 1, l.d, l.h, l.m))
  }
  return new Date(t)
}

/** The run times of one New York calendar day: none on weekends and holidays, none after the early close. */
export function scheduleOn(iso, times) {
  const wd = new Date(`${iso}T12:00:00Z`).getUTCDay()
  const open = NYC.sessions(wd, iso).find((s) => s[2] === 'open')
  if (!open) return []
  return (times ?? []).map((t) => ({ time: t, at: etInstant(iso, t) })).filter((s) => { const l = localTime(s.at, ET); return l.h * 60 + l.m < open[1] })
}

const addDay = (iso, n) => new Date(Date.UTC(+iso.slice(0, 4), +iso.slice(5, 7) - 1, +iso.slice(8, 10) + n, 12)).toISOString().slice(0, 10)

/** Today's run times (New York day of `now`), each with what happened: 'ok' | 'fail' | 'none' (passed, no run) | 'later'. */
export function todaySlots(runs, now, times) {
  const today = localTime(now, ET).iso
  const used = new Set()
  return scheduleOn(today, times).map((s) => {
    const run = (runs ?? []).find((r) => !used.has(r) && parseDate(r.at) && Math.abs(parseDate(r.at) - s.at) <= 45 * 60_000)
    if (run) used.add(run)
    return { ...s, run: run ?? null, state: run ? (run.ok ? 'ok' : 'fail') : s.at <= now ? 'none' : 'later' }
  })
}

/** The next run after `now`: { at, nextWords: "Next run Monday 18:15" } or null when no schedule is known. Looks ten days ahead. */
export function nextRun(now, times, tz) {
  const start = localTime(now, ET).iso
  for (let n = 0; n < 10; n++) {
    const at = scheduleOn(addDay(start, n), times).find((s) => s.at > now)?.at
    if (at) return { at, nextWords: `Next run ${dayWords(at, now, tz)} ${hhmm(at, tz)}` }
  }
  return null
}
/** "today", "tomorrow", "Monday" (within a week), else "6 Dec", in the viewer's days. */
export function dayWords(at, now, tz) {
  const a = localDate(at, tz), b = localDate(now, tz)
  const days = Math.round((Date.parse(`${a}T12:00:00Z`) - Date.parse(`${b}T12:00:00Z`)) / 86_400_000)
  if (days <= 0) return 'today'
  if (days === 1) return 'tomorrow'
  if (days < 7) return WEEKDAYS[new Date(`${a}T12:00:00Z`).getUTCDay()]
  return dayMonth(a)
}

export const whenWords = (at, now, tz) => relDay(at, now, tz)
