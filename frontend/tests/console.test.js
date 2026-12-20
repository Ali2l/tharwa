import test from 'node:test'
import assert from 'node:assert/strict'
import { PAGE_SIZES, normalizeSize, pageModel, readSize, writeSize } from '../src/data/pager.js'
import {
  agoWords, askedText, backupStatus, checksModel, noteAuthorLabel, groupDecisionsByDay, heroFigure, mergeDecisions, shiftDate, splitDetail, splitRequests, strategyCard, stripText, timelineItems, whenWords,
} from '../src/data/console.js'

test('page sizes: only 5, 10 and 50 are kept, anything else is 10', () => {
  assert.deepEqual(PAGE_SIZES, [5, 10, 50])
  assert.equal(normalizeSize('50'), 50)
  assert.equal(normalizeSize(7), 10)
  assert.equal(normalizeSize(null), 10)
})

test('pager maths: ranges, clamping and no pager up to five rows', () => {
  assert.deepEqual(pageModel({ total: 25, size: 10, page: 0 }), { visible: true, total: 25, size: 10, pages: 3, page: 0, start: 0, end: 10, from: 1, to: 10, hasPrev: false, hasNext: true })
  const last = pageModel({ total: 25, size: 10, page: 2 })
  assert.equal(last.from, 21); assert.equal(last.to, 25); assert.equal(last.hasNext, false)
  assert.equal(pageModel({ total: 25, size: 10, page: 9 }).page, 2) // a filter shrank the list
  assert.equal(pageModel({ total: 25, size: 50, page: 3 }).pages, 1)
  const small = pageModel({ total: 5, size: 5, page: 0 })
  assert.equal(small.visible, false); assert.equal(small.end, 5)
  assert.equal(pageModel({ total: 0 }).from, 0)
  assert.equal(pageModel({ total: 6, size: 5 }).visible, true)
})

test('remembered size survives blocked storage', () => {
  const mem = new Map()
  const storage = { getItem: (k) => mem.get(k) ?? null, setItem: (k, v) => mem.set(k, v) }
  assert.equal(readSize('hold', storage), 10)
  writeSize('hold', 50, storage)
  assert.equal(readSize('hold', storage), 50)
  assert.equal(readSize('ranking', storage), 10) // per table
  const blocked = { getItem() { throw new Error('blocked') }, setItem() { throw new Error('blocked') } }
  assert.equal(readSize('hold', blocked), 10)
  assert.doesNotThrow(() => writeSize('hold', 5, blocked))
})

test('dates: shifting and plain age', () => {
  assert.equal(shiftDate('2026-11-30', 1), '2026-12-01')
  assert.equal(shiftDate('2026-03-01', -1), '2026-02-28')
  const now = '2026-11-26T14:00:00Z'
  assert.equal(agoWords('2026-11-26T13:59:40Z', now), 'just now')
  assert.equal(agoWords('2026-11-26T13:59:00Z', now), '1 minute ago')
  assert.equal(agoWords('2026-11-26T12:00:00Z', now), '2 hours ago')
  assert.equal(agoWords('2026-11-22T14:00:00Z', now), '4 days ago')
  assert.equal(askedText('2026-11-26T12:00:00Z', now), 'asked 2 hours ago')
  assert.equal(askedText('nonsense', now), '')
  assert.equal(whenWords('2026-11-26T03:31:00Z', now, 'UTC'), 'today 03:31')
  assert.equal(whenWords('2026-11-25T23:10:00Z', now, 'UTC'), 'yesterday 23:10')
  assert.equal(whenWords('2026-11-20T03:31:00Z', now, 'UTC'), '20 Nov 03:31')
})

test('hero figure: change, else end value, else starting money', () => {
  assert.deepEqual(heroFigure({ change: 15, change_pct: 1.5, value_end: 1015 }), { kind: 'change', value: 15, pct: 1.5, note: null })
  assert.equal(heroFigure({ change: null, value_end: 131947, value_note: 'no_close_yet' }).kind, 'end')
  const launch = heroFigure({ change: null, value_end: null, value_start: 129645, value_note: 'no_close_yet' }, false)
  assert.equal(launch.kind, 'start'); assert.equal(launch.note, 'That day’s closing value was not saved.')
  assert.equal(heroFigure({}).kind, 'none')
  assert.equal(heroFigure({ change: 0 }).kind, 'change') // a flat day is a change of zero, not unknown
})

test('strategy card: maps Hunting to hunt and says which figure it shows', () => {
  const crypto = strategyCard({ strategy: 'crypto', value_start: 19446, value_end: null, change: null, start_is_launch: true, value_note: 'no_close_yet', state: 'active' }, false)
  assert.equal(crypto.value, 19446); assert.equal(crypto.valueLabel, 'Started with'); assert.equal(crypto.key, 'crypto')
  assert.equal(strategyCard({ strategy: 'hunting', value_end: 5, state: 'off' }).key, 'hunt')
  assert.equal(strategyCard({ strategy: 'hold', value_end: 5 }, true).valueLabel, 'Value now')
})

test('timeline: keeps order, drops bad times, strips the request prefix, splits decision detail', () => {
  const rows = timelineItems([
    { at: '2026-11-26T14:06:52Z', kind: 'request', strategy: null, title: 'Needs you: Wake the PC', detail: 'Press a key.', severity: 'warn' },
    { at: 'nope', kind: 'trade', title: 'x', severity: 'good' },
    { at: '2026-11-26T14:06:51Z', kind: 'decision', strategy: 'hunting', title: 'New list', detail: 'No halal check.\nWhy: wider choice.\nEvidence: 916 pass.', severity: 'info' },
    { at: '2026-11-26T09:00:00Z', kind: 'weird', strategy: 'crypto', title: 'Something', detail: '', severity: 'alarm' },
  ])
  assert.equal(rows.length, 3)
  assert.equal(rows[0].title, 'Wake the PC'); assert.equal(rows[0].tone, 'warn'); assert.equal(rows[0].glyph, 'request')
  assert.deepEqual(rows[1].parts, { lead: 'No halal check.', why: 'wider choice.', evidence: '916 pass.' })
  assert.equal(rows[1].tag.key, 'hunt')
  assert.equal(rows[2].kind, 'job'); assert.equal(rows[2].tone, 'down'); assert.equal(rows[2].expandable, false)
  assert.deepEqual(timelineItems(null), [])
  assert.deepEqual(splitDetail('Line one\nline two'), { lead: 'Line one\nline two', why: null, evidence: null })
})

test('requests: urgent first, then newest; done kept apart; strip words', () => {
  const rows = [
    { id: 1, status: 'open', urgency: 'normal', created_at: '2026-11-26T10:00:00Z' },
    { id: 2, status: 'open', urgency: 'urgent', created_at: '2026-11-26T08:00:00Z' },
    { id: 3, status: 'open', urgency: 'normal', created_at: '2026-11-26T12:00:00Z' },
    { id: 4, status: 'done', created_at: '2026-11-25T10:00:00Z', done_at: '2026-11-26T01:00:00Z' },
    { id: 5, status: 'cancelled', created_at: '2026-11-24T10:00:00Z', done_at: null },
  ]
  const { open, closed, urgent } = splitRequests(rows)
  assert.deepEqual(open.map((r) => r.id), [2, 3, 1])
  assert.deepEqual(closed.map((r) => r.id), [4, 5])
  assert.equal(urgent, 1)
  assert.equal(stripText(open), '3 things need you')
  assert.equal(stripText([{}]), '1 thing needs you')
  assert.equal(stripText([]), null)
})

test('decisions: grouped by local day, newest first, merged without repeats', () => {
  const rows = [
    { id: 1, at: '2026-11-25T08:00:00Z' }, { id: 3, at: '2026-11-26T09:00:00Z' }, { id: 2, at: '2026-11-26T01:00:00Z' },
  ]
  const g = groupDecisionsByDay(rows, 'UTC')
  assert.deepEqual(g.map((x) => [x.date, x.items.map((r) => r.id)]), [['2026-11-26', [3, 2]], ['2026-11-25', [1]]])
  assert.deepEqual(mergeDecisions([{ id: 3, v: 'new' }, { id: 2 }], [{ id: 2, v: 'old' }, { id: 1 }]).map((r) => [r.id, r.v]), [[3, 'new'], [2, undefined], [1, undefined]])
  assert.deepEqual(groupDecisionsByDay(null), [])
})

test('backup line: fresh, old, none and failed', () => {
  const now = '2026-11-26T12:00:00Z'
  assert.deepEqual(backupStatus({ last_at: '2026-11-26T03:31:00Z', count: 12, location: 'bot' }, now, 'UTC'), { tone: 'ok', head: 'Last backup: today 03:31, 12 kept', sub: '', where: 'Kept on the bot’s computer' })
  assert.equal(backupStatus({ last_at: '2026-11-23T03:31:00Z', count: 3, location: 'mirror' }, now, 'UTC').tone, 'warn')
  assert.equal(backupStatus({ last_at: null, count: 0 }, now).head, 'No backup yet')
  assert.equal(backupStatus({ last_at: '2026-11-26T03:31:00Z', count: 1, last_error: 'Disk is full.' }, now, 'UTC').head, 'The last backup failed')
  assert.equal(backupStatus(null, now).tone, 'warn')
})

test('daily checks: failed first, only applicable ones counted, quiet when none written', () => {
  const day = [
    { key: 'a', title: 'A', title_failed: 'A failed', ok: true, detail: 'fine' }, { key: 'b', title: 'B', title_failed: 'B failed', ok: null, detail: 'n/a' },
    { key: 'c', title: 'C', title_failed: 'C failed', ok: false, detail: 'broke' }, { key: 'd', title: 'D', ok: true, detail: '' },
  ]
  const m = checksModel(day)
  assert.deepEqual(m.items.map((c) => c.key), ['c', 'a', 'd', 'b'])
  assert.deepEqual(m.items.map((c) => c.title), ['C failed', 'A', 'D', 'B'])
  assert.equal(checksModel([{ key: 'legacy', title: 'Original title', ok: false }]).failed[0].title, 'Original title')
  assert.equal(m.summary, '2 of 3 checks passed'); assert.equal(m.tone, 'bad'); assert.equal(m.applicable, 3)
  assert.equal(checksModel([{ key: 'a', title: 'A', ok: true }]).summary, '1 of 1 check passed')
  assert.equal(checksModel(day.filter((c) => c.ok !== false)).tone, 'good')
  assert.equal(checksModel([{ key: 'x', title: 'X', ok: null }]).summary, 'No check applied that day')
  assert.equal(checksModel(null).state, 'none'); assert.equal(checksModel([]).state, 'none')
  assert.equal(noteAuthorLabel('auto'), 'Written by the daily review')
  assert.equal(noteAuthorLabel('manual'), 'Written by the operator'); assert.equal(noteAuthorLabel(undefined), 'Written by the operator')
})
