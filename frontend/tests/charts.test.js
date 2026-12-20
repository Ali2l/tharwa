import test from 'node:test'
import assert from 'node:assert/strict'
import { indexSeries, prepareChartPoints, chartDomain, hasChartHistory, lastValidIndex } from '../src/utils/charts.js'

const series = [{ key: 'a' }, { key: 'b' }, { key: 'benchmark', dashed: true }]

test('comparisons start together and keep later gaps rather than forward filling', () => {
  const points = [
    { date: '2026-01-01', a: 40, b: null },
    { date: '2026-01-02', a: 50, b: 25 },
    { date: '2026-01-03', a: 55, b: null },
    { date: '2026-01-04', a: 60, b: 30 },
  ]
  const indexed = indexSeries(points, ['a', 'b'])
  assert.deepEqual(indexed.map(point => [point.a, point.b]), [[null, null], [100, 100], [110.00000000000001, null], [120, 120]])
  assert.equal(indexed[0].date, points[0].date)
  assert.equal(points[0].a, 40)
  assert.deepEqual(indexSeries([{ a: 10, b: null }, { a: null, b: 20 }], ['a', 'b']), [{ a: null, b: null }, { a: null, b: null }])
})

test('stacking carries known sleeve values with dates, never benchmarks or invented prehistory', () => {
  const points = [
    { date: '2026-01-01', a: 10, b: null, benchmark: 20 },
    { date: '2026-01-02', a: null, b: 5, benchmark: undefined },
    { date: '2026-01-03', a: 0, b: null, benchmark: 25 },
    { date: '2026-01-04', a: null, b: 7, benchmark: null },
  ]
  const original = structuredClone(points)
  const clean = prepareChartPoints(points, series, true)
  assert.deepEqual(clean.map(point => [point.a, point.b, point.benchmark]), [[null, null, 20], [10, 5, null], [0, 5, 25], [0, 7, null]])
  assert.deepEqual(clean[0].chartCarry, {})
  assert.deepEqual(clean[1].chartCarry, { a: { value: 10, date: '2026-01-01' } })
  assert.deepEqual(clean[2].chartCarry, { b: { value: 5, date: '2026-01-02' } })
  assert.deepEqual(clean[3].chartCarry, { a: { value: 0, date: '2026-01-03' } })
  assert.deepEqual(points, original)
  assert.equal(prepareChartPoints(points, series)[1].a, null)
  assert.deepEqual(prepareChartPoints([{ a: 10, b: null }], series), [{ a: 10, b: null, benchmark: null }])
})

test('value lines fit observed values, while stacked areas include their true total', () => {
  const domain = chartDomain([{ a: 100, b: null }, { a: 110 }], [{ key: 'a' }, { key: 'b' }])
  assert.ok(domain[0] > 90 && domain[0] < 100)
  assert.ok(domain[1] > 110 && domain[1] < 120)
  const stacked = chartDomain([{ a: 50, b: 100, benchmark: 130 }], series, true)
  assert.equal(stacked[0], 0)
  assert.ok(stacked[1] > 150)
  assert.deepEqual(chartDomain([{ a: null }], [{ key: 'a' }]), [0, 1])
})

test('history requires two real observations in a single series', () => {
  assert.equal(hasChartHistory([{ a: 1 }, { a: null, b: 2 }], series), false)
  assert.equal(hasChartHistory([{ a: 0 }, { a: 1 }], series), true)
  assert.equal(lastValidIndex([{ a: 0 }, { a: null }, { a: 7 }, { a: null }], 'a'), 2)
  assert.equal(lastValidIndex([{ a: null }], 'a'), -1)
})
