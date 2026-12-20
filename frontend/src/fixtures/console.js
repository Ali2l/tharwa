// Sample data for the owner console endpoints (today, requests, decisions, v2 system). Built from the fixture's own history and
// clock, so the numbers agree with the Overview. Shapes are exactly those in docs/dashboard-v2-api.md.
const iso = (ms) => new Date(ms).toISOString()
const HOUR = 3_600_000
const DAY = 24 * HOUR

export function createConsoleFixture(data, mode) {
  const anchor = Date.parse(data.overview.as_of)
  const todayDate = iso(anchor).slice(0, 10)
  const empty = mode === 'empty'
  const at = (date, hhmm) => `${date}T${hhmm}:00+00:00`
  const points = data.history?.points ?? []
  const sleeveNames = [['hold', 'hold'], ['hunting', 'hunt'], ['crypto', 'crypto']]
  const stateOf = (name) => {
    const s = data.overview.sleeves.find((x) => x.name === name)
    return !s || s.enabled === false ? 'off' : s.state === 'paused' ? 'paused' : 'active'
  }

  /* ------------------------------------------------------------ requests */
  let requests = empty ? [] : [
    { id: 5, key: null, created_at: iso(anchor - 35 * 60_000), source: 'operator', urgency: 'urgent', title: 'Confirm your Alpaca account details',
      detail: 'Alpaca asks you to confirm your details once. Until then it can block new orders.', steps: ['Open the Alpaca website and sign in', 'Go to Account, then Verification', 'Press Confirm and tell me when it is done'],
      status: 'open', done_at: null, done_via: null, announced_at: null },
    { id: 4, key: null, created_at: iso(anchor - 2 * HOUR), source: 'operator', urgency: 'normal', title: 'Check the Anthropic balance',
      detail: 'Hunting’s analyst is paid from this balance.', steps: ['Open the Anthropic console, Billing', 'Keep at least 50 dollars and turn on auto-reload'],
      status: 'open', done_at: null, done_via: null, announced_at: null },
    { id: 3, key: null, created_at: iso(anchor - 7 * HOUR), source: 'operator', urgency: 'normal', title: 'Wake the PC',
      detail: 'The bot is asleep with the PC. After this wake it stays on by itself.', steps: ['Press any key on the PC'],
      status: 'open', done_at: null, done_via: null, announced_at: null },
    { id: 2, key: null, created_at: iso(anchor - 2 * DAY), source: 'operator', urgency: 'normal', title: 'Add a payment card to the Anthropic account',
      detail: 'Without a card the analyst stops when the free credit ends.', steps: ['Open Billing', 'Add the card'],
      status: 'done', done_at: iso(anchor - 2 * DAY + 3 * HOUR), done_via: 'telegram', announced_at: null },
    { id: 1, key: null, created_at: iso(anchor - 4 * DAY), source: 'operator', urgency: 'normal', title: 'Choose the cloud server plan',
      detail: 'The smallest plan is enough for now.', steps: [],
      status: 'done', done_at: iso(anchor - 4 * DAY + 5 * HOUR), done_via: 'dashboard', announced_at: null },
  ]
  // sample knob for layout checks: ?requests=12 adds open requests, so the nav badge shows two digits
  const extra = Number(new URLSearchParams(globalThis.location?.search ?? '').get('requests')) || 0
  for (let i = 0; i < Math.min(extra, 40); i++) {
    requests.unshift({ id: 100 + i, key: null, created_at: iso(anchor - (8 + i) * HOUR), source: 'operator', urgency: 'normal', title: `Sample request ${i + 1}`, detail: 'Added to check the layout.', steps: [], status: 'open', done_at: null, done_via: null, announced_at: null })
  }
  const openCount = () => requests.filter((r) => r.status === 'open').length

  /* ----------------------------------------------------------- decisions */
  const d = (id, when, area, title, what, why, evidence = '') => ({ id, at: when, area, title, what, why, evidence, author: 'operator' })
  const decisions = empty ? [] : [
    d(7, iso(anchor - 5 * HOUR), 'hold', 'Keep Hold at 25 stocks', 'Hold keeps buying the top 25 stocks of its list. Nothing changes.', 'Smaller lists missed too many good months in the past-data test.', 'Past-data test: 25 stocks made 11.2% a year, 15 stocks made 9.4%.'),
    d(6, iso(anchor - 7 * HOUR), 'money', 'API spending capped at 7 dollars a day', 'Analyst up to 5 dollars, daily review up to 1.50, headline sorting up to 0.50.', 'Owner agreed; review after one month.'),
    d(5, iso(anchor - 9 * HOUR), 'hunting', 'An idea is reviewed when its expected gain is reached', 'The analyst must write a new reason to keep holding, otherwise the stock is sold.', 'Hunting had no way to secure a gain after the event it bet on.'),
    d(4, iso(anchor - 26 * HOUR), 'hunting', 'Hunting picks from 916 large US companies', 'No halal check for Hunting. The list is the S&P 500, Nasdaq 100 and S&P MidCap 400 members that trade at least 20 million dollars a day.', 'News ideas need a wider choice than 214 stocks.', '916 companies pass the floor today.'),
    d(3, iso(anchor - 28 * HOUR), 'crypto', 'A coin in a broken trend is sold on any later day', 'The sell rule no longer depends on the exact day the trend broke.', 'A sale that failed on that day was never retried.'),
    d(2, iso(anchor - 30 * HOUR), 'crypto', 'Crypto trades on the Alpaca paper account', 'Real paper orders replace simulated fills. Signals stay on Binance prices; only coins Alpaca offers are bought.', 'A real record of fills and fees is needed before real money.', 'Past-data test at Alpaca’s 0.25% fee: 23.5% a year, worst drop 47%. Holding Bitcoin made 39%.'),
    d(1, iso(anchor - 52 * HOUR), 'system', 'The bot moves to an always-on server', 'The PC’s sleep timers are switched off now; a cloud server follows.', 'The bot must run when the PC sleeps.'),
  ]

  /* --------------------------------------------------------------- today */
  const nextJobs = [
    { job: 'crypto_check', strategy: 'crypto', title: 'Crypto nightly check', at: iso(Date.parse(`${todayDate}T00:05:00Z`) + DAY) },
    { job: 'daily_summary', strategy: null, title: 'Daily summary', at: iso(Date.parse(`${todayDate}T05:00:00Z`) + DAY) },
    { job: 'halal_check', strategy: 'hold', title: 'Hold halal check', at: iso(Date.parse(`${todayDate}T15:00:00Z`) + DAY) },
    ...(data.hold?.next_rebalance_date && !empty ? [{ job: 'hold_rebalance', strategy: 'hold', title: 'Hold monthly rebalance', at: `${data.hold.next_rebalance_date}T15:00:00+00:00` }] : []),
  ]
  const items = (date) => {
    if (empty) return date === todayDate ? [{ at: at(date, '20:55'), kind: 'start', strategy: null, title: 'Bot launched with $100,000 across three strategies', detail: '', severity: 'good' }] : []
    if (date === todayDate) {
      return [
        { at: at(date, '19:40'), kind: 'request', strategy: null, title: 'Needs you: Confirm your Alpaca account details', detail: 'Alpaca asks you to confirm your details once.', severity: 'warn' },
        { at: at(date, '18:20'), kind: 'decision', strategy: 'hold', title: 'Keep Hold at 25 stocks', detail: 'Hold keeps buying the top 25 stocks of its list. Nothing changes.\nWhy: Smaller lists missed too many good months in the past-data test.\nEvidence: Past-data test: 25 stocks made 11.2% a year, 15 stocks made 9.4%.', severity: 'info' },
        { at: at(date, '16:42'), kind: 'fixed', strategy: 'hold', title: 'Problem fixed: stock prices load again', detail: 'Prices came back after 14 minutes. Nothing was missed.', severity: 'good' },
        { at: at(date, '16:28'), kind: 'problem', strategy: 'hold', title: 'Problem: stock prices won’t load', detail: 'The price service did not answer. The bot waits and tries again.', severity: 'warn' },
        { at: at(date, '15:12'), kind: 'resume', strategy: null, title: 'All buying resumed', detail: '', severity: 'good' },
        { at: at(date, '14:55'), kind: 'pause', strategy: null, title: 'All buying paused', detail: 'Paused by you from the dashboard.', severity: 'warn' },
        { at: at(date, '14:31'), kind: 'trade', strategy: 'hold', title: 'Hold bought 3 stocks', detail: 'Bought NVDA, MSFT and COST for $4,812 in total.', severity: 'good' },
        { at: at(date, '14:00'), kind: 'job', strategy: 'hold', title: 'Hold finished the halal check', detail: '', severity: 'info' },
        { at: at(date, '00:06'), kind: 'trade', strategy: 'crypto', title: 'Crypto bought 1 coin and sold 1', detail: 'Bought LINK, sold AVAX. Fees $2.34.', severity: 'good' },
      ]
    }
    if (date === iso(anchor - DAY).slice(0, 10)) {
      return [
        { at: at(date, '20:16'), kind: 'job', strategy: 'hunting', title: 'Hunting’s analyst finished its review', detail: 'One idea was rejected, none opened.', severity: 'info' },
        { at: at(date, '14:00'), kind: 'job', strategy: 'hold', title: 'Hold finished the halal check', detail: '', severity: 'info' },
        { at: at(date, '00:05'), kind: 'job', strategy: 'crypto', title: 'Crypto finished its nightly check, bought nothing', detail: '', severity: 'info' },
      ]
    }
    return []
  }
  const noteFor = (date) => (empty ? null : date === todayDate
    ? { written_at: at(date, '20:40'), author: 'manual', text: 'A calm day. Hold bought three stocks after the monthly check, and prices dropped out for fourteen minutes in the afternoon and came back on their own. Crypto swapped one coin. Nothing needs a decision today, except the Alpaca confirmation.' }
    : date === iso(anchor - DAY).slice(0, 10) ? { written_at: at(date, '07:35'), author: 'auto', text: 'Quiet. One Hunting idea was rejected because the evidence stayed weak.' } : null)

  /* ------------------------------------------------------ daily checks */
  const TITLES = {
    bot_up: 'The bot stayed running', jobs_ran: 'The scheduled checks ran', records_match: 'The records match the accounts', problems: 'Problems are being resolved',
    safety: 'The strategies are within their safety limits', spend: 'The AI stayed within its daily budgets', backup: 'A recent backup exists',
  }
  const PASSED = {
    bot_up: 'The longest gap was 1 minute.', jobs_ran: 'All 4 scheduled checks ran.', records_match: 'Stock account and Crypto account agree with the records.',
    problems: 'No current problem has been open for more than a day.', safety: 'Current strategies are within their safety limits.',
    spend: 'Hunting used $1.84 of $5.00; the daily review used $0.07 of $1.50.', backup: 'The newest backup is from 03:31 that day.',
  }
  const dayChecks = (kind) => (empty ? null : kind === 'passed' ? Object.keys(TITLES).map((key) => ({ key, title: TITLES[key], ok: true, detail: PASSED[key] }))
    : kind === 'failed' ? Object.keys(TITLES).map((key) => (key === 'records_match'
      ? { key, title: TITLES[key], title_failed: 'The records and an account disagree', ok: false, detail: 'Crypto account: BTC is 0.012 in the account but 0.010 in the records.' }
      : key === 'spend' ? { key, title: TITLES[key], ok: null, detail: 'Hunting was switched off, so no AI budget applied that day.' }
      : { key, title: TITLES[key], ok: true, detail: PASSED[key] })) : null)
  const checksFor = (date) => {
    const back = (n) => iso(anchor - n * DAY).slice(0, 10)
    return date === back(1) ? dayChecks('passed') : date === back(2) ? dayChecks('failed') : null
  }

  function today(date) {
    const day = date ?? todayDate
    const i = points.findIndex((p) => p.date === day)
    const cur = i >= 0 ? points[i] : null
    const prev = i > 0 ? points[i - 1] : null
    const pctOf = (a, b) => (a != null && b ? ((a - b) / b) * 100 : null)
    const strategies = sleeveNames.map(([api, key]) => {
      const end = cur?.sleeves?.[key] ?? null, start = prev?.sleeves?.[key] ?? null
      const change = end != null && start != null ? end - start : null
      return { strategy: api, value_start: start, value_end: end, change, change_pct: pctOf(end, start), state: stateOf(key), start_is_launch: false, end_is_carried: false, ...(cur ? {} : { value_note: 'no_close_yet' }) }
    })
    const end = cur?.total ?? null, start = prev?.total ?? null
    const list = items(day)
    return {
      date: day, is_today: day === todayDate, timezone: 'Asia/Riyadh',
      summary: {
        value_start: start, value_end: end, change: end != null && start != null ? end - start : null, change_pct: pctOf(end, start), strategies,
        start_is_launch: false, end_is_carried: false, ...(cur ? {} : { value_note: 'no_close_yet' }),
        orders: list.filter((x) => x.kind === 'trade').length * 3, jobs_ran: list.filter((x) => x.kind === 'job' || x.kind === 'trade').length,
        jobs_failed: 0, problems_opened: list.filter((x) => x.kind === 'problem').length, problems_fixed: list.filter((x) => x.kind === 'fixed').length, requests_open: openCount(),
      },
      items: list, operator_note: noteFor(day), checks: checksFor(day), next: nextJobs,
    }
  }

  /* ---------------------------------------------------------- v2 system */
  const system = () => ({
    saved_copy: false, mode: 'paper',
    backup: empty ? { last_at: null, count: 0, last_error: null, location: 'bot' } : { last_at: at(todayDate, '00:31'), count: 12, last_error: null, location: 'bot' },
    requests_open: openCount(),
  })

  /* --------------------------------------------- Crypto: the Alpaca account */
  // sample knob for the three states: ?account=mismatch | stale | none (default: records match; the empty sample has no account)
  const variant = new URLSearchParams(globalThis.location?.search ?? '').get('account') ?? (empty ? 'none' : 'match')
  function cryptoExtras() {
    if (variant === 'none') return { execution: 'simulated', reserved_cash: 0, account: null }
    const value = data.overview.sleeves.find((x) => x.name === 'crypto')?.value ?? 19446.77
    const orders = [
      { at: at(todayDate, '00:06'), symbol: 'LINK/USDT', side: 'buy', status: 'filled', quantity: 88.4, price: 18.47, value: 1632.75, fee: 4.08, note: '' },
      { at: at(todayDate, '00:06'), symbol: 'AVAX/USDT', side: 'sell', status: 'filled', quantity: 22.5, price: 31.42, value: 706.95, fee: 1.77, note: '' },
      { at: at(todayDate, '00:05'), symbol: 'SOL/USDT', side: 'buy', status: 'partly filled', quantity: 6.2, price: 142.1, value: 881.02, fee: 2.2, note: 'About half arrived. The rest is still waiting.' },
      { at: at(todayDate, '00:05'), symbol: 'DOGE/USDT', side: 'buy', status: 'rejected', quantity: null, price: null, value: null, fee: null, note: 'Alpaca does not offer this coin.' },
      { at: at(todayDate, '00:05'), symbol: 'ETH/USDT', side: 'buy', status: 'waiting', quantity: 0.4, price: 3050, value: 1220, fee: null, note: '' },
      { at: iso(anchor - 2 * DAY).slice(0, 10) + 'T00:06:00+00:00', symbol: 'BTC/USDT', side: 'buy', status: 'filled', quantity: 0.031, price: 60500, value: 1875.5, fee: 4.69, note: '' },
      { at: iso(anchor - 2 * DAY).slice(0, 10) + 'T00:05:00+00:00', symbol: 'XRP/USDT', side: 'sell', status: 'not sent', quantity: 900, price: 0.62, value: 558, fee: null, note: 'The bot stopped before sending it.' },
      { at: iso(anchor - 3 * DAY).slice(0, 10) + 'T00:06:00+00:00', symbol: 'ADA/USDT', side: 'sell', status: 'filled', quantity: 2400, price: 0.41, value: 984, fee: 2.46, note: '' },
    ]
    const mismatch = variant === 'mismatch'
    return {
      execution: 'alpaca_paper', reserved_cash: mismatch ? 412.5 : 0,
      account: {
        cash: 50000 - value + 8300, equity: 50000, stale: variant === 'stale', read_at: variant === 'stale' ? at(todayDate, '20:10') : at(todayDate, '20:59'),
        strategy_cash: 8300, strategy_value: value,
        match: { ok: !mismatch, checked_at: at(todayDate, '00:13'), differences: mismatch ? [{ symbol: 'BTC/USDT', recorded: 0.01, account: 0.012 }, { symbol: 'LINK/USDT', recorded: 88.4, account: 0 }] : [] },
        orders, dust: [{ symbol: 'DOGE/USDT', quantity: 0.4, value: 0.06 }],
      },
    }
  }

  return {
    cryptoExtras,
    today,
    system,
    requests: (status) => (status === 'open' ? requests.filter((r) => r.status === 'open') : requests),
    decisions: (limit, beforeId) => decisions.filter((r) => beforeId == null || r.id < beforeId).slice(0, limit),
    markDone(id, doneAt) {
      const row = requests.find((r) => String(r.id) === String(id))
      if (!row) return null
      if (row.status === 'open') { row.status = 'done'; row.done_at = doneAt; row.done_via = 'dashboard'; row.key = null }
      return row
    },
  }
}
