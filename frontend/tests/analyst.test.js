import test from 'node:test'
import assert from 'node:assert/strict'
import { briefingModel, dateWords, dayWords, durationWords, etInstant, headlineOf, nextRun, orderedRuns, runFacts, runStatus, scheduleOn, searchesOf, todaySlots } from '../src/pages/Hunting/analyst.js'

const usd = (v, d) => `$${Number(v).toFixed(d)}`

test('failed runs get one plain sentence from the error class, never the raw error', () => {
  assert.equal(runStatus({ ok: true }).word, 'Done')
  assert.equal(runStatus({ ok: false, error_class: 'credit', error: 'Traceback ... 402' }).reason, 'The AI account is out of credit.')
  assert.equal(runStatus({ ok: false, error_class: 'key' }).reason, 'The AI key was refused.')
  assert.match(runStatus({ ok: false, error_class: 'temporary' }).reason, /temporary problem/)
  assert.equal(runStatus({ ok: false, error: 'Run timed out after 120 seconds' }).word, 'Timed out')
  assert.equal(runStatus({ ok: false, error: 'KeyError: x', error_class: 'weird' }).reason, 'The run stopped with an error.')
  assert.equal(runStatus(null), null)
})

test('facts line: each part only when known; no dash before "searches"', () => {
  assert.deepEqual(runFacts({ cost_usd: 0.7451, web_searches: 8, duration_seconds: 131, ideas_proposed: 2, ideas_opened: 2 }, usd), ['2 min 11 s', '$0.75', '8 searches', 'Wrote 2 ideas, opened 2'])
  assert.deepEqual(runFacts({ cost_usd: 0.7451, usage: { web_search_requests: 1 } }, usd), ['$0.75', '1 search'])
  assert.deepEqual(runFacts({ cost_usd: 1 }, usd), ['$1.00'])
  assert.equal(searchesOf({}), null); assert.equal(searchesOf({ web_searches: 0 }), 0)
  assert.equal(durationWords(45), '45 s'); assert.equal(durationWords(120), '2 min'); assert.equal(durationWords(null), null)
})

test('briefing: cleaned up, calendar by date, unknown values fall back, null for an old run', () => {
  assert.equal(briefingModel(null), null); assert.equal(briefingModel({ headline: ' ' }), null)
  const b = briefingModel({
    headline: 'Up day.', mood: 'weird',
    moving: [{ symbols: [{ symbol: 'MU', listed: true }, { symbol: 'XYZ', listed: false }, 'SNDK'], direction: 'sideways', why: 'Rebound.' }, { symbols: [], why: '' }],
    calendar: [{ date: '2026-12-03', event: 'B' }, { date: '2026-12-02', event: 'A', if_good: 'g', if_bad: 'b' }],
    watching: [{ title: 'T', stance: 'avoid', symbols: [], note: 'n' }], caveats: ['c', ' '],
  })
  assert.equal(b.mood, null); assert.equal(b.moving.length, 1); assert.deepEqual(b.moving[0].symbols.map((s) => [s.symbol, s.listed]), [['MU', true], ['XYZ', false], ['SNDK', true]])
  assert.equal(b.moving[0].direction, 'flat'); assert.deepEqual(b.calendar.map((c) => c.event), ['A', 'B']); assert.equal(b.watching[0].stance, 'avoid'); assert.deepEqual(b.caveats, ['c'])
  assert.equal(dateWords('2026-12-02'), 'Wed 2 Dec')
})

test('the one clean sentence: the headline, or the first plain sentence of old notes', () => {
  assert.equal(headlineOf({ briefing: { headline: 'Calm.', mood: 'calm' } }).text, 'Calm.')
  const old = headlineOf({ briefing: null, brief: '**Market brief for Friday.** My search ran out. More.' })
  assert.equal(old.text, 'Market brief for Friday.'); assert.equal(old.fromNotes, true)
  assert.equal(headlineOf({ brief: '' }), null)
  assert.deepEqual(orderedRuns([{ at: '2026-11-26T10:00:00Z' }, { at: 'x' }, { at: '2026-11-27T10:00:00Z' }]).map((r) => r.at), ['2026-11-27T10:00:00Z', '2026-11-26T10:00:00Z'])
})

test('run times are New York times shown in the viewer zone; weekends and holidays have none', () => {
  assert.equal(etInstant('2026-11-30', '10:15').toISOString(), '2026-11-30T15:15:00.000Z') // winter: UTC-5
  assert.equal(etInstant('2026-07-01', '10:15').toISOString(), '2026-07-01T14:15:00.000Z') // summer: UTC-4
  assert.deepEqual(scheduleOn('2026-11-28', ['10:15']), []) // Saturday
  assert.deepEqual(scheduleOn('2026-12-25', ['10:15']), []) // Christmas
  assert.deepEqual(scheduleOn('2026-11-27', ['10:15', '13:00', '15:15']).map((s) => s.time), ['10:15']) // half day: closes at 13:00
  assert.deepEqual(scheduleOn('2026-11-30', ['10:15', '13:00', '15:15']).map((s) => s.time), ['10:15', '13:00', '15:15'])
})

test('next run: the weekend points at Monday, in the viewer clock', () => {
  const sat = new Date('2026-11-28T09:00:00Z')
  const n = nextRun(sat, ['10:15', '13:00', '15:15'], 'Asia/Riyadh')
  assert.equal(n.at.toISOString(), '2026-11-30T15:15:00.000Z'); assert.equal(n.nextWords, 'Next run Monday 18:15')
  assert.equal(nextRun(new Date('2026-11-30T10:00:00Z'), ['10:15'], 'UTC').nextWords, 'Next run today 15:15')
  assert.equal(nextRun(new Date('2026-11-30T20:00:00Z'), ['10:15'], 'UTC').nextWords, 'Next run tomorrow 15:15')
  assert.equal(nextRun(new Date('2026-11-30T20:00:00Z'), [], 'UTC'), null)
  assert.equal(dayWords(new Date('2026-12-09T10:00:00Z'), new Date('2026-11-30T10:00:00Z'), 'UTC'), '9 Dec')
})

test('today slots: which ran, which passed without a run, which are later', () => {
  const now = new Date('2026-11-30T18:00:00Z') // 13:00 in New York
  const slots = todaySlots([{ at: '2026-11-30T15:16:00Z', ok: true }], now, ['10:15', '13:00', '15:15'])
  assert.deepEqual(slots.map((s) => s.state), ['ok', 'none', 'later'])
})
