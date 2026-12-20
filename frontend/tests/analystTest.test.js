import test from 'node:test'
import assert from 'node:assert/strict'
import { VERDICT, analystTestModel, ideaRows, moneyLine, progressOf, questionsOf, ruleLines, waitLine } from '../src/pages/Hunting/analystTest.js'

const RULE = { min_ideas: 10, percentile_pass: 55, percentile_fail: 45, assumed_cost_bps: 5, registered: '2026-11-28' }
const FACTS = { closed_ideas: 12, total_closed_ideas: 14, ideas_needed: 10, excess_count: 12, percentile_count: 12, wait_count: 4, mean_excess_after_cost: 0.021, mean_pick_percentile: 61.4, mean_wait_value: -0.012, dollars_above_sp500: 212, api_spend_usd: 18.2, net_usd: 193.8 }

test('verdict words', () => {
  assert.equal(VERDICT.too_early.label, 'Too early to say'); assert.equal(VERDICT.adds_value.label, 'Yes, so far'); assert.equal(VERDICT.no_evidence.label, 'No evidence yet'); assert.equal(VERDICT.worse.label, 'No: it did worse')
})

test('three questions with a state each, from the rule thresholds', () => {
  const [a, b, c] = questionsOf(FACTS, RULE)
  assert.equal(a.state, 'pass'); assert.equal(a.value, '+2.1 pts on average')
  assert.equal(b.state, 'pass'); assert.equal(b.value, 'Beat 61%'); assert.match(b.passLine, /55% or more/)
  assert.equal(c.state, 'pass'); assert.equal(c.value, 'Net +$194')
  assert.equal(questionsOf({ ...FACTS, mean_pick_percentile: 50 }, RULE)[1].state, 'unclear')
  assert.equal(questionsOf({ ...FACTS, mean_pick_percentile: 44 }, RULE)[1].state, 'fail')
  assert.equal(questionsOf({ ...FACTS, mean_excess_after_cost: -0.01, net_usd: -5 }, RULE).map((q) => q.state).join(), 'fail,pass,fail')
  assert.deepEqual(questionsOf({}, RULE).map((q) => q.state), ['waiting', 'waiting', 'waiting'])
})

test('money line, wait line, progress', () => {
  assert.equal(moneyLine(FACTS), 'Earned $212 more than the S&P 500 · the analyst cost $18 · net +$194')
  assert.equal(moneyLine({ ...FACTS, dollars_above_sp500: -40, net_usd: -58 }), 'Earned $40 less than the S&P 500 · the analyst cost $18 · net −$58')
  assert.equal(moneyLine({ ...FACTS, net_usd: null }), null)
  assert.match(waitLine(FACTS), /^Waiting for a sign cost 1\.2% on average \(4 ideas\)/); assert.match(waitLine({ wait_count: 1, mean_wait_value: 0.03 }), /helped by 3\.0% on average \(1 idea\)/)
  assert.equal(waitLine({ wait_count: 0 }), null)
  const p = progressOf({ closed_ideas: 3, ideas_needed: 10, total_closed_ideas: 5 }, RULE)
  assert.equal(p.words, '3 of 10 finished ideas'); assert.equal(p.frac, 0.3); assert.match(p.extra, /5 ideas have closed in all/)
  assert.equal(progressOf({}, RULE).words, '0 of 10 finished ideas'); assert.equal(progressOf({ closed_ideas: 12, ideas_needed: 10 }, RULE).frac, 1); assert.equal(progressOf({ closed_ideas: 12, ideas_needed: 10 }, RULE).words, '12 finished ideas (10 needed)')
})

test('rule lines carry the fixed date and the thresholds', () => {
  const l = ruleLines(RULE)
  assert.equal(l[0], 'The rule was fixed on 28 Nov, before any results, and cannot change with them.'); assert.match(l[1], /at least 10 finished ideas/); assert.match(l[1], /0\.05% a trade/); assert.match(l[2], /never changes trading by itself/)
})

test('idea rows: provisional, pick words, what waiting did', () => {
  const [r, p] = ideaRows([
    { id: 1, title: 'A', opened: '2026-11-02T15:00:00Z', closed: '2026-11-20T15:00:00Z', return: 0.05, excess_after_cost: 0.021, pick_percentile: 72.4, wait_value: { wait_value: 0.012 }, provisional: false },
    { id: 2, title: 'B', opened: '2026-11-10T15:00:00Z', closed: null, return: -0.01, excess_after_cost: null, pick_percentile: null, wait_value: null, provisional: true },
  ])
  assert.equal(r.retText, '+5.0%'); assert.equal(r.excessText, '+2.1 pts'); assert.equal(r.pickText, 'Beat 72%'); assert.equal(r.waitText, 'Waiting helped 1.2%'); assert.equal(r.provisional, false)
  assert.equal(p.provisional, true); assert.equal(p.excessText, '–'); assert.equal(p.waitText, null); assert.equal(p.closed, null)
  assert.deepEqual(ideaRows(null), [])
})

test('the model: null for an unusable answer, whole for a good one', () => {
  assert.equal(analystTestModel(null), null); assert.equal(analystTestModel('<html>'), null); assert.equal(analystTestModel({ verdict: 'maybe' }), null)
  const m = analystTestModel({ verdict: 'too_early', summary: 'Wait.', facts: { closed_ideas: 0, ideas_needed: 10 }, rule: RULE, ideas: [] })
  assert.equal(m.tag.label, 'Too early to say'); assert.equal(m.progress.words, '0 of 10 finished ideas'); assert.equal(m.money, null); assert.equal(m.ideas.length, 0)
})
