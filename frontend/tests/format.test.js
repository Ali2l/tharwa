import test from 'node:test'
import assert from 'node:assert/strict'
import { money, number, changePercent, levelPercent, fractionPercent, date, dateTime, parseDate } from '../src/utils/format.js'
import { num, money as figureMoney, signedMoney, pct, pts, price, qty, shares, stamp, relDay, zoneLabel, pointLabel, phaseLabel } from '../src/utils/figures.js'

test('missing and invalid values are never converted into zero or exposed as NaN', () => {
  for (const value of [null, undefined, NaN, Infinity, '', ' ', 'unavailable', false, {}]) {
    assert.equal(money(value), '–')
    assert.equal(number(value), '–')
    assert.equal(changePercent(value), '–')
    assert.equal(levelPercent(value), '–')
    assert.equal(fractionPercent(value), '–')
    for (const format of [num, figureMoney, signedMoney, pct, pts, price, qty, shares]) {
      assert.equal(format(value), '–')
    }
  }
  for (const value of [null, undefined, '', 'not a date', '2026-02-30', '2026-02-30T12:00:00Z']) {
    assert.equal(date(value), '–')
    assert.equal(dateTime(value), '–')
  }
})

test('currency and numeric quantities preserve zeros, grouping, precision, and signs', () => {
  assert.equal(money(12500.5), '$12,500.50')
  assert.equal(money(-1250, { signed: true }), '-$1,250.00')
  assert.equal(money(0, { signed: true }), '+$0.00')
  assert.equal(money(0.00345, { decimals: 5 }), '$0.00345')
  assert.equal(number(1234.567, 2), '1,234.57')
  assert.equal(num(1234.567), '1,234.57')
  assert.equal(figureMoney(12500.5, 2), '$12,500.50')
  assert.equal(signedMoney(-1250), '−$1,250.00')
  assert.equal(signedMoney(-0), '$0.00')
  assert.equal(signedMoney(-0.001), '$0.00')
  assert.equal(num(0), '0.00')
  assert.equal(figureMoney(0), '$0')
  assert.equal(shares(12.34567), '12.3457')
})

test('levels and changes preserve distinct units and only changes have explicit positive signs', () => {
  assert.equal(changePercent(2.05), '+2.1%')
  assert.equal(changePercent(-1.28), '-1.3%')
  assert.equal(changePercent(-0), '+0.0%')
  assert.equal(changePercent(0.125), '+0.1%')
  assert.equal(levelPercent(60.7919), '60.8%')
  assert.equal(levelPercent(3.7837), '3.8%')
  assert.equal(levelPercent(-0), '0.0%')
  assert.equal(levelPercent(-1.28), '-1.3%')
  assert.equal(fractionPercent(0.39), '39.0%')
  assert.equal(fractionPercent(0.125), '12.5%')
  assert.equal(figureMoney(5.63, 2), '$5.63')
  assert.equal(signedMoney(5.63), '+$5.63')
  assert.equal(pct(5.31), '+5.31%')
  assert.equal(pct(5.31, 2, false), '5.31%')
  assert.equal(pct(-0), '0.00%')
  assert.equal(pts(1.9), '+1.9 pts')
})

test('naive timestamps are UTC and calendar dates remain local calendar dates', () => {
  const previous = process.env.TZ
  process.env.TZ = 'America/Los_Angeles'
  try {
    assert.equal(parseDate('2026-11-25 01:30:00').toISOString(), '2026-11-25T01:30:00.000Z')
    assert.equal(dateTime('2026-11-25 01:30:00'), 'Nov 24, 2026, 5:30 PM')
    assert.equal(date('2026-11-25'), 'Nov 25, 2026')
    assert.equal(dateTime('2026-11-25'), 'Nov 25, 2026')
    assert.equal(date('2024-02-29'), 'Feb 29, 2024')
  } finally {
    if (previous === undefined) delete process.env.TZ
    else process.env.TZ = previous
  }
})

test('moments read in the viewer zone, named once, and market phases read in plain words', () => {
  const at = '2026-11-25T21:00:00+00:00'
  assert.equal(stamp(at, { zone: true, tz: 'Asia/Riyadh' }), '26 Nov · 00:00 Riyadh')
  assert.equal(stamp(at, { tz: 'UTC' }), '25 Nov · 21:00')
  assert.equal(stamp('2026-11-25 21:00:00', { tz: 'America/New_York' }), '25 Nov · 16:00') // naive timestamps are UTC
  assert.equal(stamp(null), '–')
  assert.equal(relDay(new Date('2026-11-25T20:00:00Z'), new Date('2026-11-26T02:46:00Z'), 'Asia/Riyadh'), 'Yesterday 23:00')
  assert.equal(relDay(new Date('2026-11-25T20:00:00Z'), new Date('2026-11-26T02:46:00Z'), 'America/New_York'), 'Today 15:00') // still 25 Nov in New York
  assert.equal(zoneLabel('America/Argentina/Buenos_Aires'), 'Buenos Aires')
  assert.equal(zoneLabel('Etc/GMT-3'), 'UTC+3')
  assert.equal(pointLabel({ time: Date.parse(at) / 1000 }, 'Asia/Riyadh'), '26 Nov · 00:00')
  assert.equal(pointLabel({ date: '2026-11-25' }), '25 Nov')
  assert.deepEqual(['overnight', 'pre_market', 'market_open', 'after_hours', 'AFTER_HOURS', 'half_day'].map(phaseLabel), ['Market closed', 'Pre-market', 'Market open', 'After hours', 'After hours', 'Half day'])
  assert.equal(phaseLabel(null), null)
})
