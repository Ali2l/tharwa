import test from 'node:test'
import assert from 'node:assert/strict'
import { mirrorStatusText } from '../src/data/mirror.js'

test('mirror notice hides live/unknown states and shows saved timestamps in local time', () => {
  assert.equal(mirrorStatusText(null), null)
  assert.equal(mirrorStatusText({ source: 'live', copy_at: '2026-11-26T22:30:00Z' }), null)
  assert.equal(
    mirrorStatusText({ source: 'copy', copy_at: '2026-11-26T22:30:00Z' }, 'Asia/Riyadh'),
    'Saved copy from 27 Nov · 01:30 Riyadh. The bot cannot be reached from this computer.',
  )
  for (const copy_at of [null, 'invalid']) {
    assert.equal(mirrorStatusText({ source: 'copy', copy_at }), 'No saved copy yet. The bot cannot be reached from this computer.')
  }
})

import { mirrorBannerParts } from '../src/data/mirror.js'
test('the saved copy notice splits into a lead and a reason', () => {
  assert.deepEqual(mirrorBannerParts('Saved copy from 26 Nov. The bot cannot be reached.'), { lead: 'Saved copy from 26 Nov.', rest: 'The bot cannot be reached.' })
  assert.deepEqual(mirrorBannerParts('One sentence'), { lead: 'One sentence', rest: '' })
  assert.equal(mirrorBannerParts(null), null)
})

import { isLocalHost, writeAccess, COPY_CONTROL_HINT, REMOTE_CONTROL_HINT } from '../src/data/mirror.js'
test('one rule for writing: local address, saved copy, remote address, sample data', () => {
  for (const h of ['127.0.0.1', 'localhost', '::1', '[::1]', 'LOCALHOST']) assert.equal(isLocalHost(h), true)
  for (const h of ['mrmrktkt', '192.168.1.20', '127.0.0.2', 'localhost.evil.com', '', null]) assert.equal(isLocalHost(h), false)
  assert.deepEqual(writeAccess({ hostname: '127.0.0.1' }), { blocked: false, reason: null, hint: '' })
  assert.deepEqual(writeAccess({ hostname: 'mrmrktkt' }), { blocked: true, reason: 'remote', hint: REMOTE_CONTROL_HINT })
  assert.deepEqual(writeAccess({ hostname: 'localhost', isCopy: true }), { blocked: true, reason: 'copy', hint: COPY_CONTROL_HINT })
  assert.equal(writeAccess({ hostname: 'mrmrktkt', isCopy: true }).reason, 'copy') // the copy is the sharper truth
  assert.equal(writeAccess({ hostname: 'mrmrktkt', fixtures: true }).blocked, false)
})
