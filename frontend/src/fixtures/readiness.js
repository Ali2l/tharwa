// Sample data for GET /api/v2/readiness. `early` is the real answer from the bot's second day;
// `advanced` is built from it: most machine and record checks met, the evidence still needing a look, the owner's items mixed.
const EARLY = {
 "as_of": "2026-11-27T03:00:00+00:00",
 "window_days": 14,
 "groups": [
  {
   "key": "machine",
   "title": "The bot as a machine",
   "items": [
    {
     "key": "uptime",
     "group": "machine",
     "title": "The bot stayed running",
     "state": "not_yet",
     "detail": "0 of 14 days have a passing saved check. Days without a saved result are still waiting for evidence.",
     "progress": {
      "have": 0,
      "need": 14
     },
     "source": "computed"
    },
    {
     "key": "daily_checks",
     "group": "machine",
     "title": "Daily checks passed",
     "state": "not_yet",
     "detail": "5 of 5 applicable checks passed across 1 of 14 days. More complete days of saved checks are needed.",
     "progress": {
      "have": 5,
      "need": 5
     },
     "source": "computed"
    },
    {
     "key": "records_match",
     "group": "machine",
     "title": "Records match the accounts",
     "state": "not_yet",
     "detail": "0 of 14 days have a passing saved check. Days without a saved result are still waiting for evidence.",
     "progress": {
      "have": 0,
      "need": 14
     },
     "source": "computed"
    },
    {
     "key": "backups",
     "group": "machine",
     "title": "Daily backups exist",
     "state": "not_yet",
     "detail": "0 of 14 days have a saved mirror copy. Missing dates: 2026-11-13, 2026-11-14, 2026-11-15, 2026-11-16, 2026-11-17, 2026-11-18, 2026-11-19, 2026-11-20, 2026-11-21, 2026-11-22, 2026-11-23, 2026-11-24, 2026-11-25, 2026-11-26. The saved backup history does not yet cover the whole window.",
     "progress": {
      "have": 0,
      "need": 14
     },
     "source": "computed"
    },
    {
     "key": "problems",
     "group": "machine",
     "title": "Problems resolved within a day",
     "state": "not_yet",
     "detail": "No saved problem stayed open for more than 24 hours in this window. A full 14 days of problem history is not yet available.",
     "progress": null,
     "source": "computed"
    }
   ]
  },
  {
   "key": "strategies",
   "title": "The paper record",
   "items": [
    {
     "key": "hold_rebalances",
     "group": "strategies",
     "title": "Hold monthly rebalances",
     "state": "not_yet",
     "detail": "Completed dates: none saved. Next scheduled date: 2026-12-01.",
     "progress": {
      "have": 0,
      "need": 2
     },
     "source": "computed"
    },
    {
     "key": "hold_record",
     "group": "strategies",
     "title": "Hold's paper record",
     "state": "not_yet",
     "detail": "2 days since launch; 0 days between the first and latest saved values, through 2026-11-25. Return since launch: +2.96%. Halal market return over saved closes 2026-11-25 to 2026-11-25: unavailable. Worst saved drop so far: +0.00%. These numbers describe the record only.",
     "progress": {
      "have": 0,
      "need": 30
     },
     "source": "computed"
    },
    {
     "key": "hunting_runs",
     "group": "strategies",
     "title": "Hunting analyst runs",
     "state": "not_yet",
     "detail": "No analyst runs have been saved yet.",
     "progress": {
      "have": 0,
      "need": 15
     },
     "source": "computed"
    },
    {
     "key": "hunting_record",
     "group": "strategies",
     "title": "Hunting's paper record",
     "state": "not_yet",
     "detail": "0 ideas opened; 0 closed. 0 of 0 closed ideas with saved S&P 500 comparisons finished ahead of it. Average result versus the S&P 500: unavailable. Analyst cost so far: $0.00.",
     "progress": {
      "have": 0,
      "need": 10
     },
     "source": "computed"
    },
    {
     "key": "crypto_checks",
     "group": "strategies",
     "title": "Crypto nightly account checks",
     "state": "not_yet",
     "detail": "1 nightly checks have a saved comparison with the real paper account and matching records. Checks without real-account comparison evidence are not counted.",
     "progress": {
      "have": 1,
      "need": 20
     },
     "source": "computed"
    },
    {
     "key": "crypto_orders",
     "group": "strategies",
     "title": "Crypto buys and sells recorded",
     "state": "not_yet",
     "detail": "0 real paper buys and 0 real paper sells filled and booked, with a later matching account comparison. At least one of each is needed; simulated fills do not count.",
     "progress": {
      "have": 0,
      "need": 2
     },
     "source": "computed"
    },
    {
     "key": "safety",
     "group": "strategies",
     "title": "No strategy safety pauses",
     "state": "not_yet",
     "detail": "No saved strategy safety pause is active or occurred in the last 14 days. A full 14 days of operating history is not yet available.",
     "progress": null,
     "source": "computed"
    }
   ]
  },
  {
   "key": "evidence",
   "title": "The evidence",
   "items": [
    {
     "key": "evidence_hold",
     "group": "evidence",
     "title": "Does Hold beat the market?",
     "state": "attention",
     "detail": "No evidence that it does. On 2017 to 2026 the rule made 13.6 percent a year; holding the same 60 large stocks without ranking made 13.5 percent and the S&P 500 made 14.0 percent. Expect results close to the market, with drops of about 30 percent in a bad year.",
     "progress": null,
     "source": "manual"
    },
    {
     "key": "evidence_crypto",
     "group": "evidence",
     "title": "Does Crypto's rule beat holding coins?",
     "state": "attention",
     "detail": "On 2023 to 2026 it made about 23 percent a year at Alpaca's fee and avoided most altcoin crashes, but simply holding Bitcoin made 39 percent. The result depends on a handful of winning trades.",
     "progress": null,
     "source": "manual"
    },
    {
     "key": "evidence_hunting",
     "group": "evidence",
     "title": "Does Hunting work?",
     "state": "not_yet",
     "detail": "Unknown. An AI analyst cannot be tested on the past, so only its own record counts. It started on 27 November 2026.",
     "progress": null,
     "source": "manual"
    }
   ]
  },
  {
   "key": "owner",
   "title": "Your part",
   "items": [
    {
     "key": "live_account",
     "group": "owner",
     "title": "Live Alpaca account approved",
     "state": "done",
     "detail": "Approved. Cash only, no borrowing; crypto trading enabled.",
     "progress": null,
     "source": "manual"
    },
    {
     "key": "live_funded",
     "group": "owner",
     "title": "Money in the live account",
     "state": "not_yet",
     "detail": "The live account holds no money yet.",
     "progress": null,
     "source": "manual"
    },
    {
     "key": "live_key",
     "group": "owner",
     "title": "A fresh live key on the server",
     "state": "not_yet",
     "detail": "Create a new live key at go-live and type it straight onto the server. The current one passed through chat.",
     "progress": null,
     "source": "manual"
    },
    {
     "key": "live_scope",
     "group": "owner",
     "title": "Which strategies go live, and how much",
     "state": "not_yet",
     "detail": "Your decision: the amount, the split, and whether Hold keeps its rule, becomes a plain basket of the 60 largest halal stocks, or is replaced by the SPUS fund.",
     "progress": null,
     "source": "manual"
    },
    {
     "key": "go_decision",
     "group": "owner",
     "title": "Your go or no-go",
     "state": "not_yet",
     "detail": "Planned for late December 2026, after the first monthly rebalance and a month of daily checks.",
     "progress": null,
     "source": "manual"
    }
   ]
  }
 ],
 "counts": {
  "done": 1,
  "not_yet": 17,
  "attention": 2
 },
 "disclaimer": "These are facts about the bot and its paper record. They are not advice and do not predict profit."
}

const set = (data, key, patch) => { for (const g of data.groups) for (const i of g.items) if (i.key === key) Object.assign(i, patch) }
const recount = (data) => {
  const all = data.groups.flatMap((g) => g.items)
  data.counts = { done: all.filter((i) => i.state === 'done').length, not_yet: all.filter((i) => i.state === 'not_yet').length, attention: all.filter((i) => i.state === 'attention').length }
  return data
}

export function createReadinessFixture(variant, asOf) {
  const data = structuredClone(EARLY)
  data.as_of = asOf ?? data.as_of
  if (variant === 'none') return { ...data, groups: [], counts: { done: 0, not_yet: 0, attention: 0 } }
  if (variant !== 'advanced') return recount(data)
  const ok = (key, have, need, detail) => set(data, key, { state: 'done', progress: { have, need }, detail })
  ok('uptime', 14, 14, '14 of 14 days have a passing saved check.')
  ok('daily_checks', 70, 70, '70 of 70 applicable checks passed across 14 of 14 days.')
  ok('records_match', 14, 14, '14 of 14 days have a passing saved check.')
  set(data, 'backups', { state: 'not_yet', progress: { have: 13, need: 14 }, detail: '13 of 14 days have a saved mirror copy. Missing dates: 2026-11-19. The saved backup history does not yet cover the whole window.' })
  set(data, 'problems', { state: 'done', detail: 'No saved problem stayed open for more than 24 hours in the last 14 days.' })
  ok('hold_rebalances', 2, 2, 'Completed dates: 2026-11-02, 2026-12-01. Next scheduled date: 2027-01-04.')
  ok('hold_record', 41, 30, '41 days since launch; 40 days between the first and latest saved values. Return since launch: +3.10%. Worst saved drop so far: -2.40%. These numbers describe the record only.')
  ok('hunting_runs', 15, 15, '15 analyst runs have been saved.')
  set(data, 'hunting_record', { state: 'not_yet', progress: { have: 6, need: 10 }, detail: '9 ideas opened; 6 closed. 3 of 6 closed ideas with saved S&P 500 comparisons finished ahead of it. Analyst cost so far: $38.20.' })
  ok('crypto_checks', 20, 20, '20 nightly checks have a saved comparison with the real paper account and matching records.')
  ok('crypto_orders', 2, 2, '4 real paper buys and 3 real paper sells filled and booked, with a later matching account comparison.')
  set(data, 'safety', { state: 'done', detail: 'No saved strategy safety pause is active or occurred in the last 14 days.' })
  set(data, 'live_funded', { state: 'done', detail: 'The live account holds money.' })
  set(data, 'live_key', { state: 'not_yet', detail: 'Create a new live key at go-live and type it straight onto the server.' })
  return recount(data)
}
