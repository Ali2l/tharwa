// Sample for GET /api/v2/analyst-test. ?analyst=too_early (the real state: no finished ideas) | few | adds_value | no_evidence | worse | none (404).
const TITLES = [
  'Memory prices recover after a sharp fall', 'Grid investment supports power-management orders', 'Cloud spending steadies software margins', 'Medical procedures recover with stable reimbursement',
  'Industrial chip demand improves as inventories clear', 'Domestic goods demand supports rail and discount retail', 'Networking demand catches up with compute investment', 'Retail margin recovery meets weaker demand',
  'Banks gain as rates stay high', 'Defence orders lift suppliers', 'Oil services recover with drilling plans', 'Consumer staples hold up in a soft market', 'Software de-rating floor after earnings', 'AI hardware reversal after a print',
]
const RULE = { min_ideas: 10, percentile_pass: 55, percentile_fail: 45, assumed_cost_bps: 5, registered: '2026-11-28' }

function ideas(n, provisional, tilt) {
  const day = (d) => new Date(Date.UTC(2026, 9, 20) + d * 86_400_000).toISOString()
  return Array.from({ length: n + provisional }, (_, i) => {
    const prov = i >= n
    const wob = Math.sin(i * 2.3)
    const excess = tilt.excess + wob * 0.03
    const ret = excess + 0.01 + Math.cos(i) * 0.005
    const waited = i % 3 === 0
    return {
      id: 200 + i, title: TITLES[i % TITLES.length], opened: day(i * 2 - 60 + 40), closed: prov ? null : day(i * 2 - 40 + 40), return: Number(ret.toFixed(4)), excess_after_cost: prov ? null : Number(excess.toFixed(4)),
      pick_percentile: prov ? null : Math.max(5, Math.min(97, Math.round(tilt.pick + wob * 18))),
      wait_value: waited && !prov ? { buy_at_once_return: Number((ret - 0.012).toFixed(4)), actual_return: Number(ret.toFixed(4)), wait_value: Number((0.012 * (wob > 0 ? 1 : -1)).toFixed(4)) } : null,
      invested_usd: 900 + i * 40, provisional: prov,
      pick_comparison: { value: tilt.pick, included: 40, excluded: 3, membership: 'index list on the day', reason: null }, measurement_window: { start: day(i * 2 - 60 + 40), end: day(i * 2 - 40 + 40) },
    }
  })
}

export function createAnalystTestFixture(anchorIso, variant) {
  const v = { too_early: { n: 0, prov: 0, verdict: 'too_early' }, few: { n: 3, prov: 1, verdict: 'too_early' }, adds_value: { n: 12, prov: 2, verdict: 'adds_value' }, no_evidence: { n: 10, prov: 1, verdict: 'no_evidence' }, worse: { n: 11, prov: 1, verdict: 'worse' } }[variant] ?? { n: 0, prov: 0, verdict: 'too_early' }
  const tilt = { too_early: { excess: 0.012, pick: 58 }, few: { excess: 0.012, pick: 58 }, adds_value: { excess: 0.024, pick: 63 }, no_evidence: { excess: 0.006, pick: 50 }, worse: { excess: -0.03, pick: 36 } }[variant] ?? { excess: 0, pick: 50 }
  const list = ideas(v.n, v.prov, tilt)
  const done = list.filter((i) => !i.provisional)
  const mean = (a) => (a.length ? a.reduce((s, x) => s + x, 0) / a.length : null)
  const waits = done.filter((i) => i.wait_value)
  const dollars = v.n ? Math.round(done.reduce((s, i) => s + i.excess_after_cost * i.invested_usd, 0)) : null
  const spend = v.n ? Number((v.n * 1.5).toFixed(2)) : 0.75
  const summary = {
    too_early: v.n ? `Only ${v.n} ideas have finished, and the test needs ${RULE.min_ideas}. It is too early to say whether the analyst earns its keep.` : 'No idea has finished yet, and the test needs 10. It is too early to say whether the analyst earns its keep.',
    adds_value: 'After 12 finished ideas the analyst is ahead of the S&P 500 after costs, its picks beat most alternatives, and it earned more than it cost. So far it passes.',
    no_evidence: 'After 10 finished ideas the analyst is slightly ahead of the S&P 500, but its picks do not clearly beat the alternatives. There is no evidence yet that it adds value.',
    worse: 'After 11 finished ideas the analyst is behind the S&P 500 after costs, and its picks beat fewer than half of the alternatives. So far it does worse than simply buying the index.',
  }[v.verdict === 'too_early' ? 'too_early' : variant]
  return {
    as_of: anchorIso, verdict: v.verdict, summary,
    facts: {
      closed_ideas: v.n, total_closed_ideas: v.n, ideas_needed: RULE.min_ideas, excess_count: v.n, percentile_count: v.n, wait_count: waits.length,
      mean_excess_after_cost: v.n ? Number(mean(done.map((i) => i.excess_after_cost)).toFixed(4)) : null, mean_pick_percentile: v.n ? Number(mean(done.map((i) => i.pick_percentile)).toFixed(1)) : null,
      mean_wait_value: waits.length ? Number(mean(waits.map((i) => i.wait_value.wait_value)).toFixed(4)) : null, dollars_above_sp500: dollars, api_spend_usd: spend, net_usd: dollars == null ? null : Number((dollars - spend).toFixed(2)),
    },
    rule: RULE, ideas: list,
  }
}
