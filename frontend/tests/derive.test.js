import assert from 'node:assert/strict'
import test from 'node:test'
import { gainSinceStart, groupOf, indexedBasePoint, performanceRows, rebalanceAt, rebalanceWhen, rowsKey, startValue } from '../src/data/derive.js'
import { dayFigure, dayMove, intradayPoints, seriesId, valueSeries } from '../src/data/series.js'
import { huntingOf } from '../src/data/strategies.js'
import { benchmarkFigure } from '../src/pages/Overview/model.js'
import { monthKicker, monthStart, monthsOf } from '../src/pages/Reports/derive.js'
import { holdRows, holdRowsKey, robustSpan } from '../src/pages/Hold/derive.js'
import { cryptoRows, cryptoRowsKey, isLevel, leftOutGroups, reasonWords, runLate } from '../src/pages/Crypto/derive.js'

test('ideas group entry and exit transitions as open, and untraded endings separately', () => {
  for (const [status, expected] of [
    ['waiting', 'waiting'], ['pending_entry', 'open'], ['open', 'open'], ['closing', 'open'],
    ['rejected', 'ended'], ['expired', 'ended'], ['closed', 'closed'],
  ]) assert.equal(groupOf(status), expected)
})

test('rebalance stays at 10:00 New York through both daylight-saving changes', () => {
  for (const [date, utc] of [
    ['2026-03-06', '2026-03-06T15:00:00.000Z'], ['2026-03-09', '2026-03-09T14:00:00.000Z'],
    ['2026-10-30', '2026-10-30T14:00:00.000Z'], ['2026-11-02', '2026-11-02T15:00:00.000Z'],
  ]) assert.equal(rebalanceAt(date).toISOString(), utc)
  assert.equal(rebalanceAt(null), null)
  assert.equal(rebalanceAt('not a date'), null)
})

test('rebalance timing advances overdue weekends across DST and recognizes the active session', () => {
  const upcoming = rebalanceWhen('2026-11-02', new Date('2026-10-30T13:00:00Z'))
  assert.deepEqual(upcoming, { at: new Date('2026-11-02T15:00:00Z'), state: 'upcoming', since: null })
  const overdue = rebalanceWhen('2026-10-30', new Date('2026-10-31T16:00:00Z'))
  assert.deepEqual(overdue, { at: new Date('2026-11-02T15:00:00Z'), state: 'overdue', since: '2026-10-30' })
  const now = new Date('2026-11-02T15:01:00Z')
  assert.deepEqual(rebalanceWhen('2026-10-30', now), { at: now, state: 'now', since: '2026-10-30' })
  assert.equal(rebalanceWhen(null, now), null)
})

test('since-start dollars come from the funded budget, not the first daily close (day one read $0)', () => {
  // real day one: one daily close equal to today's value, +1.776% since launch on $129,645.12
  assert.equal(Math.round(gainSinceStart(131947.41264105885, 1.7758439621827549) * 100) / 100, 2302.29)
  assert.equal(gainSinceStart(19446.77, 0), 0)
  assert.equal(gainSinceStart(null, 2), null)
  assert.equal(gainSinceStart(100, null), null)
})

test('performance rows skip a series that never has a value instead of blanking every line', () => {
  const daily = [
    { date: '2026-11-25', total: 100, sleeves: { hold: 60, hunt: null, crypto: 15 }, benchmark_value: 100 },
    { date: '2026-11-26', total: 110, sleeves: { hold: 66, hunt: null, crypto: 15 }, benchmark_value: 105 },
  ]
  const rows = performanceRows(daily)
  assert.deepEqual(rows.map((r) => [r.portfolio, r.hold, r.hunt, r.crypto, r.bench]), [[100, 100, null, 100, 100], [110.00000000000001, 110.00000000000001, null, 100, 105]])
  assert.equal(rows[0].time, undefined)
  // a series that appears later still sets the common start (indexed to 100 there), as before
  assert.equal(performanceRows([daily[0], { ...daily[1], sleeves: { hold: 66, hunt: 25, crypto: 15 } }])[1].portfolio, 100)
})

test('indexed chart labels use the same base as their rows when the first comparison is missing', () => {
  const points = [
    { date: '2026-11-25', total: 100, value: 60, sleeves: { hold: 60, hunt: 25, crypto: 15 }, benchmark_value: null, benchmark_index: null, btc_index: null },
    { date: '2026-11-27', total: 100, value: 60, sleeves: { hold: 60, hunt: 25, crypto: 15 }, benchmark_value: 100, benchmark_index: 100, btc_index: 100 },
  ]
  for (const [build, key, lines] of [
    [performanceRows, rowsKey, ['portfolio', 'hold', 'hunt', 'crypto', 'bench']],
    [holdRows, holdRowsKey, ['hold', 'bench']],
    [cryptoRows, cryptoRowsKey, ['crypto', 'basket', 'btc']],
  ]) {
    const rows = build(points), base = indexedBasePoint(rows)
    assert.equal(rows.length, 2)
    assert.equal(base.date, '2026-11-27')
    assert.equal(base, rows[1])
    for (const line of lines) assert.equal(base[line], 100)
    const fromFirst = build([{ ...points[0], benchmark_value: 100, benchmark_index: 100, btc_index: 100 }, points[1]])
    assert.notEqual(key(rows), key(fromFirst)) // same values and endpoints, different indexing date
    const withoutComparison = build(points.map((p) => ({ ...p, benchmark_value: null, benchmark_index: null, btc_index: null })))
    assert.equal(indexedBasePoint(withoutComparison), withoutComparison[0])
  }
  assert.equal(indexedBasePoint(null), null)
  assert.equal(indexedBasePoint([]), null)
})

test('series and row identities notice corrected values at every point and stay stable on identical polls', () => {
  const points = [0, 1, 2].map((i) => ({
    date: `2026-11-${23 + i}`, time: 1795442400 + i * 86400, at: `2026-11-${23 + i}T21:00:00Z`,
    total: 100 + i, value: 60 + i, sleeves: { hold: 60 + i, hunt: 25, crypto: 15 },
    benchmark_value: 100 + i, benchmark_index: 100 + i, btc_index: 100 + i,
  }))
  const series = { mode: 'daily', points, resolution: '1Day' }
  const id = seriesId(series)
  const identical = { ...series, points: points.map((p) => ({ ...p, sleeves: { crypto: p.sleeves.crypto, hunt: p.sleeves.hunt, hold: p.sleeves.hold } })) }
  assert.equal(seriesId(identical), id)
  for (const index of [0, 1, 2]) {
    for (const field of ['total', 'value', 'benchmark_value', 'benchmark_index', 'btc_index']) {
      const changed = structuredClone(series)
      changed.points[index][field] += 1
      assert.notEqual(seriesId(changed), id, `${field} at point ${index}`)
    }
    for (const strategy of ['hold', 'hunt', 'crypto']) {
      const changed = structuredClone(series)
      changed.points[index].sleeves[strategy] += 1
      assert.notEqual(seriesId(changed), id, `${strategy} at point ${index}, with unchanged total`)
    }
  }
  assert.notEqual(seriesId({ ...series, mode: 'intraday' }), id)
  assert.notEqual(seriesId({ ...series, resolution: '5Min' }), id)
  for (const [build, key, fields] of [
    [performanceRows, rowsKey, ['portfolio', 'hold', 'hunt', 'crypto', 'bench', 'drawdown', 'spread']],
    [holdRows, holdRowsKey, ['value', 'hold', 'bench', 'drawdown', 'spread']],
    [cryptoRows, cryptoRowsKey, ['crypto', 'basket', 'btc', 'drawdown', 'vsBasket', 'vsBtc']],
  ]) {
    const rows = build(points)
    assert.equal(key(build(identical.points)), key(rows))
    for (const field of fields) {
      const changed = structuredClone(rows)
      changed[1][field] += 1
      assert.notEqual(key(changed), key(rows), `interior row ${field}`)
    }
    for (const [field, value] of [['time', rows[1].time + 1], ['at', '2026-11-24T21:00:01Z'], ['date', '2026-11-26'], ['isIndexBase', true]]) {
      const changed = structuredClone(rows)
      changed[1][field] = value
      assert.notEqual(key(changed), key(rows), `interior row ${field}`)
    }
  }
})

const intraday = {
  resolution: '5Min',
  points: [
    { at: '2026-11-25T15:05:00+00:00', total: 101, sleeves: { hold: 61, hunt: 25, crypto: 15 } },
    { at: '2026-11-25T14:41:36.85+00:00', total: 100, sleeves: { hold: 60, hunt: 25, crypto: 15 } },
    { at: 'not a time', total: 1, sleeves: {} },
    { at: '2026-11-25T21:00:00+00:00', total: 102, sleeves: { hold: 62, hunt: 25, crypto: null } },
  ],
}

test('intraday points are sorted, time-stamped and shaped like the daily points of their key', () => {
  const total = intradayPoints(intraday, 'total')
  assert.deepEqual(total.map((p) => p.total), [100, 101, 102])
  assert.equal(total[0].time, Math.floor(Date.parse('2026-11-25T14:41:36.85Z') / 1000))
  assert.equal(total[0].benchmark_value, null)
  const crypto = intradayPoints(intraday, 'crypto')
  assert.deepEqual(crypto.map((p) => p.value), [15, 15, null])
  assert.deepEqual(intradayPoints(null, 'hold'), [])
  const rows = performanceRows(total)
  assert.equal(rows[0].time, total[0].time)
  assert.deepEqual(rows.map((r) => r.bench), [null, null, null])
  assert.equal(rows.at(-1).portfolio, 102)
})

test('the chart series is the daily history from ten recorded days, the intraday series before that', () => {
  const day = (i) => ({ date: `2026-12-${String(i + 1).padStart(2, '0')}`, total: 100 + i })
  const nine = Array.from({ length: 9 }, (_, i) => day(i)), ten = Array.from({ length: 10 }, (_, i) => day(i))
  assert.equal(valueSeries({ key: 'total', daily: ten, intraday }).mode, 'daily')
  assert.equal(valueSeries({ key: 'total', daily: ten, intraday }).points, ten)
  assert.equal(valueSeries({ key: 'total', daily: nine.slice(0, 1), intraday }).mode, 'intraday')
  // intraday missing or a single launch point: whatever the daily history has, or nothing to draw
  assert.equal(valueSeries({ key: 'total', daily: nine, intraday: null }).mode, 'daily')
  assert.equal(valueSeries({ key: 'total', daily: [], intraday: { points: intraday.points.slice(1, 2) } }).mode, 'none')
  assert.equal(valueSeries({ key: 'hold', daily: [{ date: '2026-11-25', value: 62 }], intraday }).points[0].value, 60)
})

test('the latest day move is close against close, or on day one the first close against the starting money', () => {
  const launchAt = '2026-11-25T14:41:36.85+00:00'
  const first = dayMove({ key: 'total', daily: [{ date: '2026-11-25', total: 102 }], intraday, launchAt })
  assert.deepEqual({ ...first, pct: Math.round(first.pct * 1e6) / 1e6 }, { change: 2, pct: 2, date: '2026-11-25', since: 'launch' })
  assert.equal(dayMove({ key: 'total', daily: [{ date: '2026-11-25', total: 102 }], intraday, launchAt: '2026-11-20T00:00:00Z' }), null)
  assert.equal(dayMove({ key: 'hold', daily: [{ date: '2026-11-25', value: 62 }, { date: '2026-11-26', value: 61 }], intraday, launchAt }).since, 'close')
  assert.equal(dayMove({ key: 'total', daily: [], intraday, launchAt }), null)
})

test('the intraday line ends on the saved close of its New York day, never on a later bar', () => {
  const daily = [{ date: '2026-11-25', total: 102.5, sleeves: { hold: 62.5, hunt: null, crypto: 15 } }]
  const end = valueSeries({ key: 'total', daily, intraday }).points.at(-1)
  assert.deepEqual([end.total, end.sleeves.hold, end.sleeves.hunt, end.sleeves.crypto], [102.5, 62.5, 25, 15]) // hunt: the close has none, the bar's value stays
  assert.equal(valueSeries({ key: 'hold', daily: [{ date: '2026-11-25', value: 62.5 }], intraday }).points.at(-1).value, 62.5)
  // a bar after 16:00 New York (a coin traded after the close) is newer than the close: the line is left as it is
  const late = { points: [...intraday.points, { at: '2026-11-25T23:00:00+00:00', total: 103, sleeves: { hold: 62, hunt: 25, crypto: 16 } }] }
  assert.equal(valueSeries({ key: 'total', daily, intraday: late }).points.at(-1).total, 103)
  const halfDay = { points: [
    { at: '2026-11-27T14:30:00Z', total: 100, sleeves: { hold: 60, hunt: 25, crypto: 15 } },
    { at: '2026-11-27T18:00:00Z', total: 102, sleeves: { hold: 62, hunt: 25, crypto: 15 } },
  ] }
  const halfDayClose = [{ ...daily[0], date: '2026-11-27' }]
  assert.equal(valueSeries({ key: 'total', daily: halfDayClose, intraday: halfDay }).points.at(-1).total, 102.5) // 13:00 New York is the close
  const afterHalfDay = { points: [...halfDay.points, { at: '2026-11-27T18:05:00Z', total: 103, sleeves: { hold: 62, hunt: 25, crypto: 16 } }] }
  assert.equal(valueSeries({ key: 'total', daily: halfDayClose, intraday: afterHalfDay }).points.at(-1).total, 103) // the 13:05 crypto move stays
  // a close of another day, and Crypto (UTC days), are left alone
  assert.equal(valueSeries({ key: 'total', daily: [{ ...daily[0], date: '2026-11-24' }], intraday }).points.at(-1).total, 102)
  assert.equal(valueSeries({ key: 'crypto', daily: [{ date: '2026-11-25', value: 9 }], intraday: { points: intraday.points.map((p) => ({ ...p, sleeves: { ...p.sleeves, crypto: 15 } })) } }).points.at(-1).value, 15)
})

test('a saved close replaces only the exact session close, never an earlier delayed intraday value', () => {
  for (const [date, before, close, after] of [
    ['2026-11-25', '20:40:00', '21:00:00', '21:00:01'],
    ['2026-11-27', '17:40:00', '18:00:00', '18:00:01'],
  ]) {
    const daily = [{ date, total: 105, value: 65, sleeves: { hold: 65, hunt: 25, crypto: 15 } }]
    for (const [time, expectedTotal, expectedHold] of [[before, 102, 62], [close, 105, 65], [after, 102, 62]]) {
      const feed = { points: [
        { at: `${date}T14:30:00Z`, total: 100, sleeves: { hold: 60, hunt: 25, crypto: 15 } },
        { at: `${date}T${time}Z`, total: 102, sleeves: { hold: 62, hunt: 25, crypto: 15 } },
      ] }
      assert.equal(valueSeries({ daily, intraday: feed }).points.at(-1).total, expectedTotal, `${date} ${time}`)
      assert.equal(valueSeries({ key: 'hold', daily, intraday: feed }).points.at(-1).value, expectedHold, `${date} ${time}`)
      assert.equal(feed.points.at(-1).total, 102)
    }
  }
})

test('a hero shows the starting money on day one instead of repeating Since start, and the day move after', () => {
  const asOf = new Date('2026-11-26T04:36:25Z')
  const start = startValue(131947.41264105885, 1.7758439621827549)
  assert.equal(Math.round(start * 100) / 100, 129645.12)
  const first = dayFigure({ move: { change: 2302.29, pct: 1.78, date: '2026-11-25', since: 'launch' }, asOf, start, startedAt: '2026-11-25T14:41:36Z' })
  assert.deepEqual([first.label, first.value, first.started], ['Starting money', '$129,645', true])
  const close = { change: -12.5, pct: -0.01, date: '2026-11-25', since: 'close' }
  // closes are New York dates: at 04:36 UTC on 26 Nov it is still 25 Nov in New York, so that close is today's
  assert.equal(dayFigure({ move: close, asOf, start }).label, 'Today')
  assert.equal(dayFigure({ move: close, asOf: new Date('2026-11-26T18:00:00Z'), start }).label, 'Last day · 25 Nov')
  assert.equal(dayFigure({ move: close, asOf, start }).value, '−$12.50')
  assert.deepEqual([dayFigure({ move: null, asOf }).label, dayFigure({ move: null, asOf }).value], ['Today', '–'])
})

test('the Overview lead over the benchmark is measured over the saved closes, the benchmark\'s own window', () => {
  const total = { return_pct_since_start: 1.78, benchmark_return_pct: 0.5 }
  assert.deepEqual(benchmarkFigure({ total, daily: [{ date: '2026-11-25', total: 131947 }] }), { value: '–', sub: 'comparison starts at the next close', tone: 'flat' })
  const two = benchmarkFigure({ total, daily: [{ date: '2026-11-25', total: 100000 }, { date: '2026-11-27', total: 101000 }] })
  assert.deepEqual(two, { value: '+0.50 pts', sub: 'ahead · halal list +0.50%', tone: 'up' }) // 1.00% over the closes, not 1.78% since launch
  assert.equal(benchmarkFigure({ total, daily: undefined }).value, '–')
})

test('a month counts from the API\'s from: the starting money in the first month, else a saved close', () => {
  const [nov] = monthsOf([{ month: '2026-11', sleeve: 'hold', from: 'budget', return_pct: 2.96, benchmark_return_pct: null, max_drawdown_pct: 0 },
    { month: '2026-11', sleeve: 'crypto', from: 'budget', return_pct: 0, benchmark_return_pct: null, max_drawdown_pct: 0 }])
  assert.equal(monthKicker(monthStart(nov, ['2026-11-25'])), 'Monthly results · from launch')
  const [dec] = monthsOf([{ month: '2026-12', sleeve: 'hold', from: '2026-11-30', return_pct: 1, benchmark_return_pct: 0.5, max_drawdown_pct: 0 }])
  assert.deepEqual(monthStart(dec, []), { kind: 'close', date: '2026-11-30', inMonth: false })
  assert.equal(monthKicker(monthStart(dec, [])), 'Monthly results · from the 30 Nov close')
  // an API without `from`: the closes decide (the last close before the month, else the month's first)
  const [old] = monthsOf([{ month: '2026-11', sleeve: 'hold', return_pct: 0, benchmark_return_pct: null, max_drawdown_pct: 0 }])
  assert.deepEqual(monthStart(old, ['2026-11-25', '2026-11-27']), { kind: 'close', date: '2026-11-25', inMonth: true })
})

test('monthly relative results exclude mismatched or unknown comparison periods', () => {
  const row = { month: '2026-11', sleeve: 'hold', from: 'budget', return_pct: 10, benchmark_return_pct: 0, benchmark_from: '2026-11-25' }
  const [first] = monthsOf([row])
  assert.equal(first.rows.hold.rel, null)
  assert.deepEqual([first.beat, first.known], [0, 0])
  for (const starts of [
    { from: '2026-11-24', benchmark_from: '2026-11-25' },
    { from: undefined, benchmark_from: '2026-11-25' },
    { from: '2026-11-25', benchmark_from: undefined },
    { from: undefined, benchmark_from: undefined },
  ]) {
    const [month] = monthsOf([{ ...row, ...starts }])
    assert.equal(month.rows.hold.rel, null)
    assert.deepEqual([month.beat, month.known], [0, 0])
  }
  const [mixed] = monthsOf([row, { ...row, sleeve: 'crypto', from: '2026-11-25T00:00:00Z', benchmark_from: '2026-11-25', benchmark_return_pct: 2 }])
  assert.equal(mixed.rows.crypto.rel, 8)
  assert.deepEqual([mixed.beat, mixed.known], [1, 1])
})

test('Hunting stays unknown until overview or settings explicitly enable it, and disabled takes precedence', () => {
  const overview = { total: { value: 15000 } }
  assert.equal(huntingOf(overview, null), null)
  assert.equal(huntingOf(null, null), null)
  assert.equal(huntingOf({ sleeves: [] }, {}), null)
  assert.equal(huntingOf({ sleeves: [{ name: 'hunt', state: 'active' }] }, {}), null)
  assert.equal(huntingOf(overview, { hunt: { enabled: false } }), 'off')
  assert.equal(huntingOf(overview, { hunt: { enabled: true } }), 'on')
  assert.equal(huntingOf({ sleeves: [{ name: 'hunt', enabled: true }] }, null), 'on')
  assert.equal(huntingOf({ sleeves: [{ name: 'hunt', enabled: true }] }, { hunt: { enabled: false } }), 'off')
  assert.equal(huntingOf({ sleeves: [{ name: 'hunt', enabled: false }] }, { hunt: { enabled: true } }), 'off')
})

test('the Crypto flat-line shortcut requires every plotted value, preserving gaps', () => {
  const points = (values) => values.map((value) => ({ value }))
  for (const missing of [null, undefined, NaN, Infinity]) {
    assert.equal(isLevel(points([15000, 15000, missing])), false)
    assert.equal(isLevel(points([15000, missing, 15000])), false)
  }
  assert.equal(isLevel(points([15000, 15000, 15000])), true)
  assert.equal(isLevel(points([0, 0])), true)
  assert.equal(isLevel(points([15000, 15000.004])), true)
  assert.equal(isLevel(points([15000, 15000.01])), false)
  assert.equal(isLevel(points([15000])), false)
})

test('the crypto run is late only after its retries had time, or when a whole day is missing', () => {
  const cfg = { run_after_utc: '00:05', retry_minutes: 30, max_attempts_per_day: 6 }
  const run = { date: '2026-11-25' }
  assert.equal(runLate(run, new Date('2026-11-26T02:00:00Z'), cfg), false) // still inside 00:05 + 3 h of retries
  assert.equal(runLate(run, new Date('2026-11-26T04:29:00Z'), cfg), true)
  assert.equal(runLate(run, new Date('2026-11-25T20:00:00Z'), cfg), false)
  assert.equal(runLate(run, new Date('2026-11-27T00:30:00Z'), cfg), true)
  assert.equal(runLate(null, new Date('2026-11-27T00:30:00Z'), cfg), false)
})

test('a scale breaks only for a real outlier tail, such as momentum of +600%', () => {
  const bulk = [-0.3, -0.1, 0, 0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.8, 1.0]
  assert.equal(robustSpan(bulk).broken, false)
  // +320% and +600% fall outside the fences and are pinned at the edge; the bulk keeps the scale
  assert.deepEqual(robustSpan([...bulk, 1.9, 3.2, 6.0]), { lo: -0.3, hi: 1.9, broken: true })
  assert.equal(robustSpan([]), null)
})

test('coins left out of the list are grouped in plain words with their own examples', () => {
  const groups = leftOutGroups({ count: 417, examples: { 'QTUM/USDT': 'not in the top-200 crypto list by market value', 'USDC/USDT': 'Excluded base asset' },
    categories: { 'not crypto': 386, excluded: 26, 'young listing': 3, 'data quality': 0, 'unsupported symbol': 2 } }, 150)
  assert.deepEqual(groups.map((g) => [g.words, g.count, g.coins]), [['Outside top 200', 386, ['QTUM']], ['Excluded', 26, ['USDC']], ['Too new', 3, []], ['Not tradable', 2, []]])
  assert.equal(reasonWords('not in the top-200 crypto list by market value'), 'Outside top 200')
  assert.equal(leftOutGroups(null), null)
})
