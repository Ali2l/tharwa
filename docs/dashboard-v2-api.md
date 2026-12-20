# V2 dashboard backend API

All routes return JSON. Every `/api/v2` route requires v2 enabled and an initialised ledger; otherwise it returns HTTP 503 with a descriptive `detail`. Unknown sleeve names return 404. Missing optional snapshots, prices, and history return nulls or empty lists. Existing endpoints retain their contracts.

## Access

The dashboard defaults to `dashboard.host: 127.0.0.1` and `dashboard.remote_read: false`. One ASGI middleware enforces access before every HTTP route and mount (including the SPA, `/assets`, documentation and unknown paths) and every WebSocket handshake. With remote reads disabled, only direct socket clients `127.0.0.1` and `::1` with a built-in local Host (`localhost`, `127.0.0.1` or `::1`) can read. Other clients receive HTTP 403; WebSockets close before acceptance with code 1008.

Every otherwise eligible request must contain exactly one valid Host header. Accepted hosts are the built-in local names and, for reads with `dashboard.remote_read: true`, exact names in `dashboard.allowed_hosts` (default `[]`). Names are case-insensitive; optional numeric ports are accepted, and IPv6 HTTP hosts use brackets, for example `[::1]:9000`. Wildcards are not supported. Missing, duplicate, malformed, or unknown Host headers return HTTP 400; WebSockets close with code 1008. A configured nonlocal Host with remote reads disabled returns 403 even from a loopback peer. Setting the bind address does not add it to the Host allowlist.

The presence of any `Forwarded`, `X-Forwarded-For`, `X-Forwarded-Host`, `X-Forwarded-Proto`, `X-Real-IP` or `Via` header makes a request remote, even when the value is empty or its socket peer is loopback. Such reads require `remote_read: true` and an allowed Host; such writes are always refused with 403. Forwarded values never authorize access, including through a reverse proxy on the same machine. The built-in Uvicorn server does not reinterpret forwarded headers as socket peers.

Every write (any HTTP method other than GET, HEAD or OPTIONS) requires a direct loopback peer, a built-in local Host and, when present, a valid local Origin. A configured `allowed_hosts` name never grants write access. If `MRMRKTKT_DASHBOARD_TOKEN` is set to a non-empty value in the server environment, writes additionally require exactly one `X-Control-Token` header matching it; missing, wrong or duplicate tokens return 401 after locality checks. The comparison is constant-time, and the secret is never logged or returned by the API. An unset or empty token leaves the existing local-write behavior in place. The browser must supply this header when the optional token is enabled; the frontend does not configure it automatically.

Because browser WebSockets bypass CORS, a supplied WebSocket Origin must be exactly one valid HTTP(S) origin naming a host from the Host allowlist; foreign, duplicate, or malformed Origins close before acceptance. Nonbrowser WebSocket clients may omit Origin. SPA files, assets and `index.html` must resolve inside the build folder; missing or externally symlinked indexes return 404. Asset paths containing backslashes, colons or NUL characters are refused on every platform.

There is no login. With `remote_read: true`, anyone who can reach the port and send an allowed Host can read dashboard data. `allowed_hosts` prevents DNS rebinding; it is not authentication. Binding to a non-loopback address logs one warning describing this exposure (or that remote clients receive 403 with remote reads off) and recommending an SSH tunnel. CORS origins remain explicitly `http://localhost:5173`, `http://localhost:3000`, and `http://127.0.0.1:5173`; there is no wildcard origin.

To view the dashboard from another machine, keep the server bound to loopback with remote reads disabled. Run this on the viewing machine:

```bash
ssh -L 9000:127.0.0.1:9000 <host>
```

Open `http://localhost:9000` in that machine's browser. SSH connects to the dashboard through the server's loopback interface, so neither an extra allowed host nor remote read access is needed.

## Response contracts

`GET /api/v2/overview`, `GET /api/v2/sleeves/{name}/history`, `GET /api/v2/hold`, `GET /api/v2/activity`, and `GET /api/v2/crypto` match the shapes in the task request. Activity is a top-level array, newest first; `limit` defaults to 30 and accepts 0–500. Hold `bought` and `sold` are arrays of raw fill dictionaries; `unfilled` contains raw unfilled-order dictionaries. Crypto `sells`/`buys` are arrays of fill dictionaries and `skipped` is a pair-to-reason dictionary.

`GET /api/v2/overview` includes top-level `account_type: "paper" | "live"`, derived from `broker.alpaca_paper`, as are the system state's `mode` and `info.mode` and v2 Telegram account labels. This is the main stock account's type, not Crypto's separate execution mode. The current frontend's shell chip is hardcoded to Paper; it does not yet consume this field and must be updated before using that UI for a live account.

Startup refuses a live broker account unless `execution.mode: live` and `v2.live_confirmed: true` (default false, set by the owner's explicit go-live decision). It also requires `v2.flatten_legacy_on_launch: false` and `v2.crypto_swing.enabled: false`: Crypto's simulated and Alpaca paper modes cannot use a live account's budget. The existing `MRMRKTKT_LIVE_TRADING=yes` confirmation remains required. A paper broker account requires `execution.mode: paper`; changing the execution label never switches the broker endpoint. All defaults remain paper.

`v2.hunt.learning_period: true` additionally refuses startup unless `broker.alpaca_paper: true` and `execution.mode: paper`, even if v2 or Hunting is disabled or live trading was confirmed. The refusal is: `Refusing to start: v2.hunt.learning_period is paper-money only; it requires broker.alpaca_paper: true and execution.mode: paper. Learning-period prompts cannot be used with real money.`

`GET /api/v2/crypto` includes top-level `execution`: `"simulated"` for `v2.crypto_swing.mode: paper`, or `"alpaca_paper"` when the strategy submits orders to its separate Alpaca paper account. This describes the configured execution mode even while orders are blocked; it never changes to simulated because the account cannot connect. `last_run.unfilled` contains the remaining quantities of unfinished orders (an empty array for historical reports or runs without remainders). The optional top-level numeric `reserved_cash` is the current dollar amount reserved for unconfirmed orders, including their fee allowance; a nonzero value can be labelled "reserved for an unconfirmed order". It is read from persisted intents even before broker recovery, remains reserved after ten-minute not-accepted retirement, and releases when the order is resolved or its seven-day retired-order recheck window expires without the order appearing. It is zero when there is no reservation (including simulated mode), and omitted when the sleeve is unavailable. Daily reports also persist their reservation amount as `reserved_cash`. Prices, stored pairs and comparison data remain Binance-based, with pairs such as `BTC/USDT` in both modes.

Crypto also includes a top-level `rule`, derived from the current configuration rather than the last run. The default is `{"mode": "top_coins", "coins": [], "max_positions": 10, "slot_pct": 10.0, "entry": "on the day the trend turns up"}`. With `v2.crypto_swing.coins: [BTC, ETH]` and no explicit sizing settings, it is `{"mode": "fixed_list", "coins": ["BTC", "ETH"], "max_positions": 2, "slot_pct": 50.0, "entry": "whenever the trend is up"}`. Explicit `max_positions` and `slot_pct` values are reported as configured. In fixed-list mode `universe` contains exactly the configured coins in their configured order as `BASE/USDT` pairs, with `volume_rank: null`; a coin without saved usable indicator data has null `state` and `days_since_flip`. Holdings from an earlier list remain in `positions` until sold and count against the position limit, but never reappear in `universe` or become buy candidates. A configured coin with unusable daily candles or no active tradable broker asset is skipped with a plain coin-specific reason in `last_run.universe_skipped.examples` and `last_run.skipped`; other configured coins continue.

In fixed-list mode Crypto's market comparison and lagging safety rule use the existing equal-weight basket of all configured coins held without the trend filter. Missing required basket data leaves the comparison unavailable rather than substituting a smaller list. Changing the list changes basket membership prospectively; previously recorded comparisons are retained. The separate comparison against Bitcoin is unchanged. The default mode retains its existing monthly coin basket, rankings and flip-day entries.

Overview `return_pct` measures value against the strategy's starting budget. `relative_pts` instead compares the strategy's change from its first saved close to its latest saved close with the index change over those same closes. A strategy's `benchmark_return_pct` and `relative_pts` are null until it has at least two saved daily values, and remain null when required comparison data is missing. The value-weighted `total.benchmark_return_pct` is null until at least one strategy has a known comparison; unused allocations contribute a flat comparison, while any other strategy with an unknown comparison makes the total comparison null.

Hunting's daily comparison starts at 100 and follows adjusted daily closes of `hunt.benchmark_symbol` (default `SPY`, the S&P 500 comparison). Its daily value and gain observation wait for a completed daily bar under the data client's 20-minute delay policy; an incomplete current session is not saved as a close. Hold retains its equal-weight halal index. Hunting's settings also include `min_dollar_volume_usd` (default 20000000): its stock list combines the S&P 500, Nasdaq 100 and S&P MidCap 400, subject to active/tradable status and the 20-trading-day average daily traded-value floor.

Crypto `last_run` also includes `attempts` (the attempt number for that UTC date; historical reports default to 1) and `universe_skipped: {"count": 2, "examples": {"PAIR/USDT": "reason"}}`. The count includes unsupported symbols and HTTP-400 responses whose JSON body contains Binance error code `-1121` (invalid symbol); examples contain at most five pair-to-reason entries. These exclusions do not abort the monthly build. Other HTTP-400 responses, undecodable error bodies, timeouts, connection errors, HTTP 429/5xx, and malformed supported-candidate data still abort it so rankings never use a partial monthly data set.

`GET /api/v2/history` has this concrete shape:

```json
{
  "points": [
    {
      "date": "2026-11-25",
      "total": 100000.0,
      "sleeves": {"hold": 60000.0, "hunt": 25000.0, "crypto": 15000.0},
      "benchmark_value": null
    }
  ]
}
```

`benchmark_value` supplies the overview chart's dashed benchmark line and is null on the first dated point because one reading does not establish a comparison. Each sleeve's contribution to the total uses its saved value on that date, otherwise its most recent earlier saved value. The comparison index travels with that saved value, including across stock-market weekends. If a sleeve has no daily records, no holdings, no transaction records, and cash exactly equal to its budget, its unused cash contributes to the total with a flat (0%) comparison. A sleeve with neither an earlier value nor a provably unused allocation stays unknown. Totals and comparisons remain null when a required component is unknown. The `sleeves` object always contains only the raw observations: no forward-filled or unused-cash value is inserted there.

Overview `total.day_change` and `total.day_change_pct` use the last two known totals from this series. `total.benchmark_return_pct` includes unused allocations at 0%; each unused sleeve's own return, benchmark, drawdown, and sparkline fields retain their existing null/empty behavior.

`GET /api/v2/live` provides a separate **display-only live estimate**:

```text
{
  as_of: UTC timestamp | null,
  market: "open" | "closed" | "pre" | "after",
  total: {official_value, live_value, change_usd, change_pct},
  strategies: {
    hold|hunt|crypto: {
      official_value, live_value, change_usd, change_pct,
      priced, positions, stale_symbols: [symbol]
    }
  },
  today: {
    total: T,
    strategies: {hold: T, hunt: T, crypto: T}
  },
  movers: {
    best: [{symbol, strategy, change_pct, change_usd}],
    worst: [{symbol, strategy, change_pct, change_usd}]
  },
  positions: [{strategy, symbol, official_price, live_price,
               change_pct, change_usd, price_at, stale}],
  prices_at: {symbol: UTC timestamp},
  note: string
}
T = {day, start_value, change_usd, change_pct, recorded_usd,
     since_record_usd, live_priced, basis, estimate}
```

`official_value` uses the same `overview` projection and recorded-close selection as
`GET /api/v2/overview`. **Official figures change only at the daily close**; before
the first recorded close, the overview's existing cash-and-position valuation
fallback still applies. This endpoint never writes values into the ledger or feeds
trading, sizing, safety, pauses, comparisons, daily records, reports, notifications,
or operator decisions. `GET /api/v2/today` is unchanged.

For a missing recorded position price, the official fallback first respects any
unexpired price already cached by overview, including a cached unavailable result.
Otherwise it uses the bounded batch's latest valid price. Before any price result
exists, required unknown prices remain null. Separate requests made before the
first daily close can observe different provider prices, as overview already does.

`live_value` is current ledger cash plus the same positive holdings, including
Crypto dust, at fresh latest prices. A missing, invalid, or stale live price keeps
that holding's official price and lists its symbol in `stale_symbols`; a holding
without either price remains unknown. Unknown required components make the
strategy and total null. `change_usd` is live minus official and `change_pct` is
that difference divided by positive official value, times 100; an unavailable or
nonpositive baseline has null percentage. Changes can include today's trades and
fees because official values remain the saved daily values.

`positions` includes every positive ledger holding in Hold, Hunting and Crypto,
including Crypto dust. A symbol held by two strategies has one row for each
strategy. It uses the exact prices already selected by this estimate and makes
no additional requests; `movers` retains its existing five-best/five-worst limit.
`official_price` is the recorded close or existing official fallback, and
`live_price` is the accepted live price or that official price when no live price
is used. `change_usd = (live_price - official_price) * quantity` and
`change_pct = (live_price / official_price - 1) * 100`. Required unknown prices
produce null changes. `price_at` is the accepted quote's UTC timestamp, otherwise
null. `stale: true` means no live quote was used, including missing or rejected
quotes, stocks locked to today's close and saved copies. A known official-price
fallback therefore has zero change and `stale: true`; it is not a fresh quote.
The existing `stale_symbols` and `prices_at` fields keep their prior semantics.

`today` is the server's display-only calculation of the day's change. For each
enabled strategy, its single identity is:

```text
value_now = strategies[name].live_value
change_usd = value_now - start_value
change_pct = change_usd / start_value * 100  (only when start_value > 0)
```

The subtraction always applies, including when no positions remain, no price is
fresh, or the stock market is closed. Cash changes from sales and fees therefore
remain in the day's result: a $10,000 starting value sold to $10,100 cash has
`change_usd: 100`, `estimate: false`. Clients display the supplied change and
percentage; they do not calculate or add any change themselves.

The records have two different meanings: **a Hold or Hunting row dated D is the
close of trading day D; a Crypto row dated U is the starting baseline of UTC day
U**. D is the current New York date and U the current UTC date. Hold and Hunting
pass D to the pure `today._start_value` function used by the Today page; Crypto
passes U. The launch timestamp is converted to the corresponding timezone before
comparing its date with that `day` argument. Stocks use the last saved row before
the supplied day; Crypto uses the row dated that day. **On launch day, when no
earlier row exists, the original launch budget takes precedence for all three
strategies**, including Crypto: funding $10,000 and a first post-fill snapshot of
$9,995 produces **−$5**, so launch fees remain visible. The Today page continues
to pass its selected owner-calendar date and timezone to the shared function.

The shared rule also retains the Today page's validated cash-boundary fallback
when a saved baseline is missing. The live view adds only two fallbacks: a
cash-only strategy with no rows or launch record can use its current official
value; Crypto whose row for U has not been written can use the latest usable
earlier row (`live_from_previous`). On ordinary days the previous Crypto interval
is never added: previous row $10,000, today's baseline $10,100, and live value
$10,110 produce today's change of **+$10**. Unknown required values remain null.
Disabled strategies have null dollar and percentage fields, `live_priced: 0`, `basis: "none"`, and
`estimate: false`. Every response is JSON-safe.

On a non-trading New York date, a stock strategy uses `last_trading_day` only if
its current value differs from its latest usable saved row by less than $0.005.
Its `day` is that row's date, which is passed to the shared starting-value rule.
Its change still uses the identity above. Otherwise the current New York date is
passed to the shared rule: stocks use the last row **before** that date, including
when a row is also saved on a non-trading date. Weekend cash changes remain
visible. Without a usable row, the ordinary fallback and active-day rules apply.

The decomposition is informational and never determines `change_usd`.
For stocks, `recorded_usd` is the row for the reported day minus `start_value`
when that row exists, otherwise zero; for Crypto it is always zero.
`since_record_usd = change_usd - recorded_usd`. A required unknown value keeps
the corresponding subtraction null. `live_priced` counts held positions revalued
at a fresh live price in this estimate; `estimate` is exactly `live_priced > 0`.
A cash-only strategy is never an estimate even when its change is nonzero.

`basis` is a wording hint derived after the numbers. For stocks on an active date,
a row dated D gives `close` when `abs(since_record_usd) < 0.005`, otherwise
`close_plus_live` when it is at least $0.005. Without a row for D, `live` applies
when `live_priced > 0` or `abs(change_usd) >= 0.005`; an unpriced, unchanged
strategy uses `none`. Crypto uses the same `live`/`none` condition, with
`live_from_previous` replacing `live` whenever its row for U is missing, including
when the launch-budget fallback supplies the baseline.

| `basis` | Tile wording |
| --- | --- |
| `close` | Today at the close |
| `close_plus_live` | Today, so far; sub-line shows `recorded_usd` as “close” and `since_record_usd` as “since then”, omitting zero parts |
| `live` / `live_from_previous` | Today, so far |
| `last_trading_day` | Last trading day · date |
| `none` | Today; sub-line contains only the supplied percentage |

The word “estimate” appears only when `estimate` is true, independently of the
basis. Thus a cash-only realized gain reads **Today, so far · +$100 (+1.0%)**
without “estimate”. The close tile uses whole dollars at $100 or more and a
two-decimal percentage: **Today at the close · +$1,330 (+0.99%)**. Mixed sub-lines
also round amounts of $100 or more to whole dollars and omit zero or unknown
parts. Labels and sub-lines wrap instead of truncating with an ellipsis.
Every non-null server `change_usd` and its supplied percentage take precedence
over the history-based official figure, regardless of `basis`. In particular,
`none` with zero shows **Today · $0.00**, never an older interval's gain. Only an
absent `today` entry or an unknown change leaves the usual official figure in
place (including older servers or unavailable live responses). Unknown basis
values use the same plain Today label without discarding a known change.

`total.day` is D. `total.start_value` and `total.change_usd` sum **every enabled,
non-off strategy**, including funded cash that has never traded. Both totals are
null if any enabled strategy has an unknown start or change, including an
unavailable account; a partial total is never shown. `total.change_pct` uses
those totals and requires a positive total start. `recorded_usd`,
`since_record_usd`, and `live_priced` are summed; `total.estimate` is true if and
only if any strategy's `estimate` is true.

The following ordered rules determine `total.basis`. A close means an enabled
stock strategy has a row dated D. The $0.005 threshold applies to **each
strategy's movement**, never to the net total. Equal and opposite movements do
not erase the fact that strategies moved after the recorded close.

| Condition (first matching rule) | `total.basis` |
| --- | --- |
| A close exists and any enabled strategy has `abs(since_record_usd) >= 0.005` | `close_plus_live` |
| A close exists and no enabled strategy has a nonzero `since_record_usd` | `close` |
| At least one stock strategy is enabled, all enabled stock strategies use `last_trading_day`, and Crypto is disabled or uses `none` | `last_trading_day` |
| No close exists, the last-trading-day condition does not apply, and any enabled strategy has `abs(change_usd) >= 0.005` or `live_priced > 0` | `live` |
| Every strategy's change is zero/unknown and none is priced live | `none` |

`live_from_previous` is a strategy-only basis. Total basis selection never
changes the arithmetic or estimate flag.
For example, stocks record **+$300** and two strategies subsequently move **+$50**
and **−$50**: the total remains **+$300**, `since_record_usd` is zero, and the
basis is `close_plus_live`. The page displays that $300 even if its history-based
fallback would include Crypto's previous interval and report $400.

The stock feed is the existing Alpaca **IEX** latest-trade source, batched across
Hold and Hunting. Trades must be positive, finite, no more than 15 minutes old
at fetch completion, not future-dated, and from the current New York regular
trading session. Crypto uses the strategy's Binance public
`ticker/price` source in one batch for held pairs, available around the clock.
`prices_at` contains provider trade timestamps for stocks and retrieval timestamps
for Crypto, whose ticker response has no trade timestamp. `priced` counts holdings
with an accepted live price; `positions` counts positive ledger holdings. Movers
compare each freshly priced holding with its official position price: positive changes go
in `best`, negative changes in `worst`, at most five each, ordered by percentage
change with deterministic dollar/symbol/strategy tie breaking. Stale holdings and
holdings without an official comparison price are excluded.

`market` describes the US stock session using the existing holiday and early-close
calendar. Outside the regular session, a stock strategy whose latest saved daily
value is already dated today in New York retains official position prices without
requesting its prices. It still uses current ledger cash, so a cash change after
the saved row remains visible. This intentional close valuation has `priced: 0`
and no stale symbols; Crypto continues to refresh. The session can be `after`
while today's recorded close is in effect.

Refreshes happen only on requests. At most one stock batch and one Crypto batch run with
isolated sessions/workers under a shared three-second deadline, without occupying
the bot's executor or data-client locks. Price results, including failures, are
cached in memory for `dashboard.live_refresh_seconds` (default 60, minimum 30).
The request starting a refresh waits at most three seconds for prices; concurrent
requests immediately use the previous price snapshot, or return `as_of: null`
before the first completion. An unfinished worker prevents overlapping provider
calls after a timeout. Ledger rows are reread coherently for every response, so a
newly saved close takes effect even while prices are cached. `as_of` dates the
price-refresh result, not the current ledger read. Provider errors log only one
fixed line containing the exception class, never its message or traceback.

The read-only mirror forwards this route to its live upstream. From a saved copy
it performs no market-data request and values positions at official prices with
the copy's ledger cash. It returns `market: "closed"`, `note: "saved copy"`,
empty movers and price timestamps, and the copy timestamp as `as_of`.
If a required official position price is missing, `live_value` and today's change
remain null while the saved official total remains available.

Saved copies also include `today`, evaluated at the copy timestamp using the same
identity and decomposition. Every `live_priced` is zero and every `estimate` is
false. Saved stock changes and cash changes remain available; no fresh-price
movement is inferred. Disabled strategies retain their nulls.

`GET /api/v2/costs` reports stock execution costs from saved Hold and Hunting order intents only:

```text
{
  as_of: UTC timestamp,
  summary: {overall: summary, hold: summary, hunt: summary},
  orders: [{
    at: UTC intent-creation timestamp, strategy: "hold" | "hunt", symbol, side,
    quantity: cumulative filled quantity, fill_price: final average fill price,
    traded_usd: quantity * fill_price,
    ref: {bid, ask, mid, usable, reason},
    spread_bps, cost_vs_mid_bps, cost_vs_mid_usd, beyond_quote_bps,
    expected_real_cost_bps
  }]
}
summary = {
  orders, orders_with_reference, orders_wide_quote, unreadable_orders,
  traded_usd, median_spread_bps,
  value_weighted_expected_real_cost_bps, expected_real_cost_usd,
  paper_cost_vs_mid_usd, worst: [{symbol, spread_bps}],
  wide_quotes: [{symbol, spread_bps}]
}
```

Only intents containing a positive recorded filled quantity and a finite positive average fill price are included. A cancelled order with a partial fill counts as one order using its cumulative filled quantity, not the requested quantity. Unfilled intents and Crypto orders are excluded. `orders` contains the newest 200 orders by intent creation time (descending event ID breaks ties); summaries cover the entire saved history. `worst` contains at most five distinct symbols, ranked by each symbol's widest observed usable spread, with symbol order breaking ties. Pre-change orders without a reference still count toward `orders` and `traded_usd`; their reference prices and cost fields are null, with `ref.usable: false` and `ref.reason: "no_quote"`. Recorded unusable quotes retain their bid, ask and midpoint with `usable: false`, and all five cost fields are null, including `spread_bps`.

`ref.reason` is null for usable quotes; otherwise it is `no_quote` for no observation, `invalid_quote` for nonpositive, crossed, nonfinite or malformed prices, `stale_quote` for unknown/invalid age or age over 60 seconds at intent creation, or `wide_quote` for a spread above 100 basis points (1%). Invalid prices take precedence over age, and stale quotes take precedence over width. Exactly 100 basis points remains usable. `orders_wide_quote` counts rejected wide-quote orders in each strategy and overall. `wide_quotes` contains at most five distinct symbols ranked by each symbol's widest rejected spread, with symbol order breaking ties; unlike the order's null cost fields, these entries retain the rejected spread for audit. Both fields cover all saved history, even orders beyond the displayed 200.

Numeric fields accept only finite numbers representable as floats. Oversized integers, NaN, infinities, booleans, strings and nested values become null; malformed references remain in the order list with `usable: false` and null cost fields when the fill itself is valid. Stock order intents whose JSON cannot be parsed are skipped and counted by `unreadable_orders` in the overall and corresponding sleeve summary, including history beyond the 200 displayed orders. Every summary includes this count, zero when none are unreadable. Successfully parsed rows with missing or invalid fills are excluded without increasing it.

With `mid = (bid + ask) / 2`, the calculations are:

| Field | Calculation |
| --- | --- |
| `spread_bps` | `(ask - bid) / mid * 10000` |
| `cost_vs_mid_bps` | Buy: `(fill_price - mid) / mid * 10000`; sell: `(mid - fill_price) / mid * 10000` |
| `cost_vs_mid_usd` | Buy: `(fill_price - mid) * quantity`; sell: `(mid - fill_price) * quantity` |
| `beyond_quote_bps` | Buy: `max(0, (fill_price - ask) / mid) * 10000`; sell: `max(0, (bid - fill_price) / mid) * 10000` |
| `expected_real_cost_bps` | `spread_bps / 2` |

Positive `cost_vs_mid` means cost and negative means a favorable fill relative to the midpoint. `orders_with_reference` counts only usable references. `median_spread_bps` is the unweighted median across those orders. `expected_real_cost_usd` sums `traded_usd * expected_real_cost_bps / 10000`; `value_weighted_expected_real_cost_bps` divides that sum by the **traded value of orders with usable references only**, then multiplies by 10000. `paper_cost_vs_mid_usd` sums their signed observed dollar costs. Missing, invalid, stale and wide references do not contribute to these estimates or to `worst`. With no usable references, the median, weighted estimate and both dollar-cost totals are null; known order counts and traded value remain numeric (zero for an empty group).

The durable intent stores the full `ref: {bid, ask, mid, last, quote_at, taken_at, age_seconds, feed, usable, reason}` before submission and `cost` when the fill is booked. `last` is null: the quote request does not fetch a separate last trade. Quotes use Alpaca's real-time **IEX** feed, not a consolidated market-wide quote; `feed` preserves that limitation for audit. A sparse single-exchange quote can be implausibly wide without reflecting market cost: EOG's 144.92 bid / 162.75 ask on 2026-12-01 implied an 11.6% spread. The shared pure usability function enforces `MAX_PLAUSIBLE_SPREAD_BPS = 100` in `mrmrktkt/sleeves/costs.py` for intent recording and dashboard recomputation, so even an older saved `usable: true` cannot admit that reference.

Age is evaluated separately at each new intent's creation and saved as `age_seconds`, so a shared quote can become stale for later orders in the plan. For legacy references without `age_seconds`, the view reconstructs age from the intent event's `created_at` minus `ref.quote_at`; `taken_at` is the shared batch's fetch time and is not used as intent time. Missing or invalid historical age is stale. Dashboard reads use this historical age, never the current request time or `as_of`; recovery never replaces an existing intent's reference. Costs derive the midpoint from bid and ask while the row preserves the saved midpoint for audit. A usable quote's half-spread is an estimate of execution cost, not a prediction of future fills or a complete estimate of market impact and fees.

Generic `execute_orders` batches all planned symbols in one quote request before the first submission. Hold shares one batch across the sells and buys in each rebalance or off-list plan; Hunting shares one batch per thesis entry or exit plan. Their existing single-order executor calls reuse that batch, preserving the order orchestration. Unavailable symbols proceed with an unusable `no_quote` reference. `v2.quote_timeout_seconds` defaults to 3 seconds and accepts finite positive values up to 3 seconds: the maximum added quote wait is this bound **per batch**, not per entire Hunting engine cycle. Timeout or quote failure never changes the trading decision. Preview/dry-run and recovery-only plans do not request quotes. A mixed plan containing old and new intents can obtain one shared batch for its new intents; old intents retain their original reference. These measurements do not debit the ledger or change order sizing, order sequence or execution decisions; a wide quote is rejected only as a cost reference, and the order is sent and booked as before.

The endpoint performs database reads and pure calculations only, with no price, broker or model calls. It uses the ordinary v2 enabled/initialised-ledger guards and the same route in the read-only mirror. `as_of` is the current UTC request time on the trading app and the snapshot's `copy_at` timestamp on a saved copy; the mirror retains its normal source/copy headers. Saved cost fields are recomputed from the saved reference and fill for consistent validation, without changing the stored intent.

`GET /api/v2/hold` adds `ranking_as_of`, a New York date (`YYYY-MM-DD`) or null. Ranking rows and position `rank`, `roe`, `momentum`, and `flags` use the newer of the latest rebalance and ranking snapshots. Snapshot date, event creation time, and event ID determine recency; an exact tie favors the rebalance snapshot. `last_rebalance` continues to use only rebalance snapshots. When none exists, saved Hold fills are grouped by rebalance run using the same order-ID/intent rules as activity, and the most recent run supplies the date and fills. Each symbol/side becomes one entry with summed quantity and quantity-weighted price; `unfilled` and `notes` are empty. Off-list-only runs are excluded. A single shared client order ID and reason are retained; mixed IDs become null and mixed reasons become an empty string.

Each Hold position also includes `why`, built entirely from saved snapshots and ledger fills. Current valuation prices are never used to reconstruct the purchase explanation:

```json
{
  "bought": {
    "date": "2026-11-25", "price": 120.0, "rank": 3, "of": 60,
    "roe": 0.61, "momentum": 3.25,
    "quality_better_than_pct": 80.0, "trend_better_than_pct": 97.0,
    "reason": "top_25", "approx_from": null
  },
  "now": {
    "rank": 3, "of": 60, "roe": 0.61, "momentum": 3.25,
    "quality_better_than_pct": 80.0, "trend_better_than_pct": 97.0,
    "as_of": "2026-11-28"
  },
  "status": "keep_top",
  "flags": [],
  "basis": "purchase",
  "sentence": "Bought on 25 Nov at rank 3 of 60; return on equity 61% beat 80% of the group; 12-month trend +325% beat 97%; today it ranks 3, so it stays."
}
```

`bought` describes the rebalance that opened the **current ownership episode**, not a later top-up or the newest ranking. Incremental fills from that opening run produce a quantity-weighted purchase `price`; later top-ups and share adjustments preserve the original explanation, while a complete sale followed by a new purchase starts a new episode. Order IDs and saved intent metadata identify the original run even when a later run recovers the order. Within that run, the first saved snapshot explicitly containing the opening order takes precedence over an earlier attempt without that fill. When transaction history is unavailable for a symbol, saved report fills provide a fallback, deduplicated per order. `reason` is `top_25` for the initial allocation and `replacement` for a later entrant; an explicit saved `first_purchase` flag takes precedence, with any true flag in that opening run preserved across retries. Otherwise saved buy-run history establishes the initial allocation. Unavailable purchase fields remain null, including reason when the purchase cannot be established.

For the initial allocation only, if all purchase rank and factor fields are unavailable, the earliest saved daily `ranking_snapshot` can supply `bought.rank`, `of`, `roe`, `momentum`, and both percentiles when dated **one to three New York calendar days after the original purchase run**. `bought.approx_from` is that ranking's `YYYY-MM-DD` date: **figures from the first saved ranking, N day(s) after the purchase**. The sentence names that first saved ranking and its date; `bought.date`, `price`, and `reason` still describe the actual purchase. `approx_from` is otherwise null. Exact or partial purchase figures are preserved without merging in later figures. A replacement purchase, a first ranking outside the window, or a symbol absent from that first ranking does not qualify; a later ranking cannot take its place. Daily rankings do not establish purchases or contribute report fills.

`now` uses the same newest saved selection as the existing position ranking fields. Both `date` and `as_of` are New York dates in `YYYY-MM-DD` form. `roe` and `momentum` are fractions; `quality_better_than_pct` and `trend_better_than_pct` are percentage points from 0 to 100. The percentiles use the selection's shared average-rank calculation (`rank(method="average", pct=True)`), multiplied by 100, with missing values excluded from each factor's denominator. `of` is the actual number of saved candidates, not the configured maximum. Historical snapshots without percentile fields can supply them only when every candidate retained that factor field; an explicit null means a known missing value, while an omitted field prevents deriving that factor's percentiles. An explicitly saved percentile null stays null.

`status` is `keep_top` when rank is within configured `holdings` (default 25), `keep_band` for the remaining ranks through configured `keep_rank` (default 40), `leaving` for a worse rank, absence from the saved candidate group, or a candidate explicitly lacking trend data, and `off_list` when the saved selection lists the symbol in `exits_off_list`. `off_list` takes precedence and means sale at the next daily check; `leaving` means sale at the next rebalance. `unknown` means there is no usable saved ranking, including an empty aborted selection, or the candidate's rank is unavailable without evidence of exclusion. Status describes the saved rule decision, not a fresh halal-list or price check.

`flags` is the union of purchase/current flags, normalized to `no_quality_data` (saved `no_roe`) and `no_trend_data` (saved `no_momentum`). `basis` is `purchase` when the sentence uses saved purchase factor figures, including the explicitly dated first-ranking approximation, and `today` when no purchase factors were saved. The latter uses today's available factors and percentiles with an explicit `Today` label, leaving unavailable purchase fields null. `today` is also the deterministic basis when neither set of factor figures is available. Partial saved purchase factors retain the existing purchase-first sentence form rather than borrowing today's missing factors.

`sentence` is a pure, model-free English explanation capped at 240 characters. It shortens wording while retaining available factor figures and the current decision, never cutting a number or ending mid-sentence; exceptionally long numeric values can require omitting a whole detail. It distinguishes historical and current missing quality, explains when filings supplied no usable return on equity and ranking uses trend alone, uses dates such as `25 Nov`, rounds percentage magnitudes below 10 to one decimal and larger magnitudes to whole numbers, and never invents missing facts. For example, without purchase factors: `Bought on 25 Nov as one of the best 25. Today it ranks 1 of 60: return on equity 127% beats 98% of the group; 12-month trend +205% beats 95%, so it stays.` The initial holding count and retention threshold use the configured rule.

Hold also exposes a top-level `rule`, independent of historical selections: `{"group_size":60,"holdings":25,"keep_rank":40,"quality":"return on equity","trend":"price change over 12 months, ignoring the latest month","next_rebalance":"2026-12-01"}`. The three counts come from current Hold configuration; `next_rebalance` shares the existing `next_rebalance_date` scheduling calculation.

`GET /api/v2/hunt` lists Hunting's actual ledger holdings with each stock's result:

```text
{
  as_of, value, cash, invested_value, cost_basis, pnl, pnl_pct,
  positions: [{
    symbol, quantity, avg_cost, last_price, price_date, value, weight_pct,
    pnl, pnl_pct, idea_id, idea_title, idea_status, conviction, learning_period,
    bought_at, days_held, may_sell_from,
    highest_gain_pct, expected_gain_pct, target_reached
  }],
  ideas: {open, waiting, closed},
  rule: {min_hold_days, max_hold_days, max_open, conviction_pct}
}
```

This is a read-only route with the same access middleware and v2 enabled/ledger
checks as Hold: disabled v2 or an uninitialised ledger returns HTTP 503 with
`detail`. It also works through the mirror's saved-copy path, without an analyst
or running Hunting engine. `as_of` is the current UTC request time, or the saved
copy's timestamp; mirror source/copy headers are unchanged. Ledger positions,
ideas, fills and proposing-run metadata are read from one database snapshot.
The only market-data path is the existing `valuation_prices` cache used by Hold
and overview; no extra quote or benchmark requests are made.

Each positive ledger holding is valued at its symbol's close in the latest
Hunting daily-price snapshot, otherwise the existing cached provider price.
`price_date` is that close's New York date (`YYYY-MM-DD`), or null for a provider
price or unavailable price. A missing price leaves that position's `value`,
`pnl` and percentages null and prevents a partial invested-value total from
being presented as complete.

Top-level `value` is the same official Hunting value as overview, and `cash` is
the same current ledger cash. `invested_value` is the sum of returned position
values; `cost_basis` is their total remaining ledger cost; `pnl` is invested
value minus cost basis and `pnl_pct` is that difference divided by positive
cost basis, times 100. Each row uses the same calculation for its own quantity
and cost. `weight_pct` is its value divided by the official Hunting value,
times 100. Values retain calculation precision; clients round dollars for display.

When holdings and cash still match the last recorded daily portfolio snapshot,
`cash + invested_value` agrees with overview's official value to the cent.
After intervening fills, overview deliberately retains its last saved portfolio
value while positions and cash describe current ownership. In that case these
two totals can differ until the next daily record; the endpoint preserves both
facts rather than adjusting a stock's price or changing overview's contract.
Before the first daily record, official value is current cash plus marked
holdings, as in overview. An empty Hunting sleeve returns `positions: []`,
zero invested value, cost basis and P&L, and null P&L percentage; available cash
and the official value are retained.

Idea fill events establish ownership. Partial fills merge into one row for each
idea and symbol, with quantity-weighted entry costs; sales reduce remaining
shares and cost. Two ideas holding one symbol therefore produce separate rows.
Ledger quantities and total remaining cost stay authoritative. If per-idea
remaining costs differ from the ledger's blended remaining basis after sales,
they are reconciled proportionally to that ledger basis, retaining each idea's
quantity and relative cost contribution. Unattributable shares still appear
with null idea metadata, holding dates and gain fields. The ledger charges
fees to cash rather than capitalizing them in `avg_cost`; this endpoint follows
that accounting and does not add those fees to position cost a second time.

`bought_at` is the first buy fill for the idea in that stock, as a UTC ISO
timestamp. `days_held` counts completed New York trading sessions after the
purchase date, using the existing holiday and early-close calendar. The purchase
date does not count. `may_sell_from` is the first trading date on which Hunting's
existing minimum-holding rule permits a discretionary close. That rule counts
the eligibility date itself, so a stock may become eligible that morning before
`days_held` increases at the close. A **proven-wrong close is not bound by the
minimum-holding period**. These fields are informational and do not change any
execution rule.

`highest_gain_pct`, `expected_gain_pct` and per-stock `target_reached` use saved
idea gain observations and target renewals, not a new price observation created
by opening this page. Unknown values remain null. Gain observations retain
their existing fee-exclusive entry-price basis, which can differ from a
reconciled ledger cost. `learning_period` comes only from the idea's proposing
judge run; missing or non-boolean provenance is null, irrespective of today's
configuration. `rule` reflects current Hunting configuration; `max_open` is
`max_open_theses` and `conviction_pct` retains its configured percentages.
Idea counts group `pending_entry`, `open` and `closing` as `open`, `waiting`
as `waiting`, and terminal `closed` or `rejected` ideas as `closed`.

`GET /api/v2/intraday` provides a read-only valuation series:

```json
{
  "resolution": "5Min",
  "from": "2026-11-25T14:30:00+00:00",
  "as_of": "2026-11-25T15:00:00+00:00",
  "points": [
    {"at": "2026-11-25T14:30:00+00:00", "total": 2000.0,
     "sleeves": {"hold": 1000.0, "hunt": 500.0, "crypto": 500.0}},
    {"at": "2026-11-25T14:40:00+00:00", "total": 2019.0,
     "sleeves": {"hold": 1019.0, "hunt": 500.0, "crypto": 500.0}}
  ],
  "reason": null
}
```

This illustrative second point represents buying two shares at $100 with a $1 fee, then valuing them at a $110 close. The response window begins at the later of launch and 30 days before `as_of`. Resolution is `5Min` through five days, `15Min` through fifteen days, and `1Hour` thereafter. For older accounts, the first visible point is the reconstructed value at the 30-day cutoff, not a reset to starting money.

All saved incremental buys and sells are replayed from initial budgets, including fees, before the visible window is clipped. A final cash difference greater than $1 or holding difference greater than 0.000001 returns `points: []` with a plain reason. Unsupported adjustment records are also refused rather than guessed. No ledger or trading state is changed.

Stock prices use one paginated multi-symbol Alpaca request, raw prices matching historical fills, SIP feed, and the existing 20-minute delayed end policy. Crypto prices use public Binance bars only for coins held within the window, through a separate short-lived client so dashboard pagination does not occupy the trading client's request lock. Only completed bars are used. Provider bar labels are normalized to UTC close times to avoid using future closes; Alpaca labels the beginning of an interval. Requests include an overlapping opening interval and up to seven days before a clipped window to seed a prior close. Alpaca calls are bounded to 30 seconds and the crypto history computation to 60 seconds. See [Alpaca bar timestamps](https://alpaca.markets/learn/stock-minute-bars) and [Binance kline fields](https://github.com/binance/binance-spot-api-docs/blob/master/rest-api.md#klinecandlestick-data).
Stock bars are limited to regular New York trading sessions using the project market calendar, with the closing price carried forward until the next session; crypto bars remain available around the clock on every day.
Saved daily values read in the same ledger snapshot replace known Hold/Hunt values only at an existing stock bar completed at that New York date's session close, recomputing the total and retaining that point through sampling; crypto values are unchanged.

The launch point starts with funded money adjusted for any simultaneous transactions, later timestamps come from bars of instruments held at that time and every in-window transaction valued with the latest known prices, and `as_of` is included when no holdings remain; sampling retains the first, final, and transaction points, fills the remaining 2,000-point allowance with bar points, and exceeds that allowance only when required points alone do. Each holding uses its last available close at or before the point. Purchase price bridges the period before its first available bar; an instrument with no valid bars at all has null value rather than an indefinite flat purchase-price curve. A missing held price makes that sleeve and the total null.

Concurrent intraday requests share one computation. Completed responses are cached in memory for five minutes; empty/failure results for 60 seconds. Provider failures, or no usable bars at all for the requested holdings, return HTTP 503 with a plain `detail`. Partial price history follows the null-value rule. `as_of` is the computation timestamp, not the timestamp of the newest delayed bar. The endpoint uses the existing `/api/v2` access middleware and enabled/initialised-ledger checks, including on cache hits. Accounts, positions, and fills are read in one deferred SQLite snapshot before network I/O.

`GET /api/v2/reports` has this concrete shape:

```json
{
  "weekly": [],
  "monthly": [
    {
      "month": "2026-11",
      "sleeve": "hold",
      "from": "budget",
      "return_pct": 5.0,
      "benchmark_return_pct": 0.4,
      "benchmark_from": "2026-11-25",
      "max_drawdown_pct": 0.0
    }
  ]
}
```

Each strategy's first month counts its return and maximum drawdown from its starting budget (`from: "budget"`), including any drop before the first saved close. Later months count from the last saved close before the month, with `from: "YYYY-MM-DD"` naming that close. Missing or invalid starting budgets leave first-month return and drawdown null. In the first month, `benchmark_return_pct` is null unless there are at least two valid saved comparison readings and the final close has a valid index; otherwise it counts from the first valid reading and includes `benchmark_from: "YYYY-MM-DD"`. In later months the comparison uses the previous saved close's index.

Weekly contains the latest 12 distinct existing hunting report payloads, newest first:

```text
{week_start, week_end, generated_at,
 missed_opportunities: [{symbol, ret_5d, had_thesis, held_hunt, held_hold, why_not}],
 opened: [{id, title}], closed: [{id, title, return}],
 track_record: {count, hit_rate, mean_excess, analyst_test,
   by_conviction: {low|medium|high: {count, hit_rate, mean_excess}}},
 judge_spend_usd, judge_runs}
```

### Hunting analyst test

`GET /api/v2/analyst-test` returns the last validated result file produced by the
separate analyst-test command. The trading process never computes measurements,
saves analyst-test evidence in its database, or schedules analyst-test work.
The live endpoint returns 503 `{detail: "not available yet"}` when a valid result
is unavailable. The read-only mirror forwards this endpoint to the live upstream;
it returns 503 if that upstream result cannot be read. It does not calculate a
replacement from the mirror database.

```text
{as_of, verdict: "too_early" | "adds_value" | "worse" | "no_evidence", summary,
 facts: {closed_ideas, total_closed_ideas, ideas_needed, excess_count, percentile_count, wait_count,
   mean_excess_after_cost, mean_pick_percentile, mean_wait_value,
   dollars_above_sp500, api_spend_usd, net_usd},
 rule: {min_ideas: 10, percentile_pass: 55, percentile_fail: 45,
   assumed_cost_bps: 5, registered: "2026-11-28"},
 ideas: [{id, title, opened, closed, return, excess_after_cost, pick_percentile,
   wait_value: {buy_at_once_return, actual_return, wait_value} | null,
   invested_usd, provisional,
   pick_comparison: {value, included, excluded, membership, reason},
   measurement_window: {start, end}}],
 ideas_truncated: boolean, generated_at,
 source_backup: {file, date},
 job: {duration_seconds, ideas_measured, ideas_reused, errors: [category]},
 stale: true /* added only when generated_at is older than 48 hours */}
```

Return values are fractions, `pick_percentile` is 0–100, and money fields are US
dollars. Dates use ISO 8601; measurement dates use New York time. An explicitly
selected backup with a nonstandard filename has `source_backup.date: null`. Missing measures
are null with their reason in `pick_comparison`. Every number is finite or null.
The cost assumption is `v2.hunt.assumed_cost_bps`, default 5 per executed side.
The verdict thresholds were registered on **2026-11-28** and cannot be changed
through configuration.

Only this endpoint includes per-idea measurements. Track records and every weekly
report attach the compact object `{as_of, verdict, summary, facts, rule, stale}`;
its `stale` is always a boolean. Historical embedded results are replaced when
serving reports, without rewriting saved reports. Newly generated weekly reports
also attach only this compact object after saving their trading statistics.
The job publishes at most 500 ideas, retaining the most recently closed/opened
ideas (creation time when neither timestamp is usable, then ID to break ties).
It preserves their existing ID order and sets `ideas_truncated: true` if any were
omitted. Facts and the verdict still cover **all** loaded ideas. The reader also
rejects results with more than 500 ideas; older files may omit `ideas_truncated`.

Run the job separately from the bot:

```sh
python -m mrmrktkt.ops analyst-test run --data-dir /var/lib/mrmrktkt
# A fixture or explicitly selected backup can be supplied with --db:
python -m mrmrktkt.ops analyst-test run --data-dir /path/to/data --db /path/to/backup.db
```

The default input is the newest `mrmrktkt-YYYYMMDD.db` in `<data_dir>/backups/`.
The command refuses `<data_dir>/mrmrktkt.db`, including aliases to that file, and
opens only the selected backup with SQLite's read-only URI (`mode=ro` and
`immutable=1`). It reads ideas, incremental fill events, order-intent costs and
analyst-run API costs from that backup. It creates no trading client and does not
import order-placement code. A damaged idea stays visible with null measurements
and reason `malformed_evidence`; it remains in the possible purchased cohort so
excluding damaged evidence cannot create a decisive verdict.
The proposal kind must be exactly `enter_now` or `wait_for_trigger`; a missing or
different kind is malformed evidence, with null measurements.

Each run copies the on-disk `stock_universe.json` index-membership cache into
`<data_dir>/analyst_test/membership/YYYY-MM-DD.json`, using the job's New York date
and observation timestamp. It uses the union of cached index members; this cache
does not contain subsequent broker-availability or liquidity filtering. Each
index's recorded `fetched_at` must be no more than three days old. Missing,
unreadable or stale cache evidence is skipped. The earliest observation of a day
is preserved, and only membership files older than 400 days in this dedicated
folder are removed. Copying today's cache does not backdate an observation to
its upstream fetch time.

The job fetches SPY and required comparison-stock daily closes through
`AlpacaDailyBars`, using the same environment credentials as the bot and no
additional retries. Requests run in a separate child process that blocks
order-client imports; its 30-second deadline includes SDK thread shutdown.
Finalized idea measurements are stored in
`<data_dir>/analyst_test/ideas/<id>.json`. Before reuse, finite numbers, percentile
ranges, structure and the measurement window against actual fill dates are
validated; invalid entries are recomputed. Closed ideas with a missing opening
membership can retain null percentiles in the cache; newly discovered valid
opening membership forces recomputation. A finalized cache retains its opening
membership proof so pruning the daily membership folder cannot invalidate old
finished measurements. Applicable waiting measures must be complete before caching. A run atomically
replaces
`<data_dir>/analyst_test/result.json` using a temporary file and rename, with mode
0640. Before any output write or retention deletion, the job verifies that
`analyst_test`, `membership` and `ideas` are real directories owned by the current
user under the resolved data directory. It holds no-follow directory descriptors,
creates files with `O_NOFOLLOW` (temporary files also use `O_EXCL`), and uses
`os.replace` within the same verified directory. Retention deletes only regular
files with exact `YYYY-MM-DD.json` membership names using directory-relative
operations; idea files use exact integer `.json` names. Symlinks or unsafe output
paths are refused with the fixed `output_confinement` category, no publication,
and a nonzero exit. It exits 0 with a one-line summary on success. Market-data failures still
produce the available result, with unavailable measures null and reason
`market_data_unavailable`, and exit nonzero. Error categories are fixed strings;
logged exceptions contain class names only, never exception messages or keys.

- `excess_after_cost` starts with the idea's actual return from its fills, subtracts
  SPY's daily-close return over that idea's own first-buy to zero-holdings window, then
  subtracts estimated executed-side costs. The saved `score.excess` is never used:
  it may have used QQQ or another benchmark. Each fill's cost uses its order
  intent's `cost.expected_real_cost_bps`, falling back to the configured assumption.
  Costs are weighted by executed dollar value and divided by invested dollars;
  unfilled intents do not count.
  Fills are replayed in chronological UTC order. Selling more than the quantity
  then owned, nonpositive quantity/price, or any nonfinite fill value makes the
  idea malformed. The window ends at the fill that closes all holdings; any fill
  after that completed round trip belongs to no measured window and also makes
  the idea malformed.
- `pick_percentile` compares the idea's actual return with stock-list members
  observed at or before the first buy and no more than seven New York calendar
  days earlier. Without such evidence it is null, `membership` is `"unavailable"`,
  and the reason is `no_membership_at_open`. Later lists and the current list never
  substitute. The exact comparison window is first buy through zero holdings. Every
  US trading session in that window must have a positive finite close for a stock
  to qualify; missing stocks count in `excluded`. The percentile is
  `100 × (lower returns + half of equal returns) / qualifying stocks`, with a
  `1e-12` absolute and relative tie tolerance. Fewer than 100 qualifying stocks
  gives null with `too_few_comparables`. Picked stocks remain eligible comparisons.
  A failed market-data batch containing any required comparison member makes that
  idea's percentile unavailable with `market_data_unavailable`; it cannot be
  calculated from the successfully fetched batches alone. This does not discard
  independent measures or validated finalized caches.
- `wait_value` applies to `wait_for_trigger` ideas. It compares the actual return
  with buying an equal-weight basket of unique proposal picks immediately, from
  proposal date to close date or, if never bought, the earlier of the deadline
  and the latest completed session. Nontrading endpoints use the preceding trading
  close. Actual return is zero if never bought;
  `wait_value = actual_return - buy_at_once_return`, so positive means waiting
  helped. Unfinished measurements are provisional and never establish a verdict.

The verdict counts closed ideas that bought. Below 10 it is `too_early`. At 10 or
more, `adds_value` requires mean excess after costs strictly above zero, mean pick
percentile at least 55, and dollars above the S&P 500 strictly greater than all
recorded analyst API spend. `worse` requires mean excess strictly below zero and
mean pick percentile strictly below 45. Otherwise it is `no_evidence`. Missing
required measurements, including an applicable waiting comparison, cannot
establish either decisive verdict. The three means
report their observation counts; the wait mean includes only closed waiting ideas
that bought. Never-bought waiting ideas retain individual measurements but are
excluded from these means. Dollars above the S&P 500 sum
`invested_usd × excess_after_cost`; `net_usd` subtracts API spend. Equality with
spend or percentile 45 passes neither strict threshold. The summary is generated
from these facts without a model call.

For 30 ideas with 900 comparison stocks and 60-day windows, market data is fetched
in batches of at most 100 unique symbols, with at most 1,000 symbols and ten
batch fetches per run. Each batch has a hard 30-second process deadline, including
SDK pagination and retries. The job
limits evidence to a 400-calendar-day span and has a 540-second internal budget;
the supplied systemd unit enforces 600 seconds and 400 MB. Evidence loading is
limited to 16 MB and 100,000 analyst-run costs. An individual
window beyond the history limit remains visible with null measures and
`resource_limit`; excessive evidence or more than 1,000 ideas aborts publication
and preserves the previous result instead of publishing a truncated cohort.

Dashboard reads accept only a valid result smaller than 2 MiB (2,097,152 bytes).
Every string must be strictly UTF-8 encodable and free of Unicode control and
format-control characters, including tabs/newlines. Limits are 400 characters
for `summary`, 200 for an idea `title`, and 100 for every other string, including
keys. Exceeding any limit rejects the **whole** result as unavailable. The job
cuts summaries and titles at a sentence or word boundary and replaces damaged
title characters. Comparison reasons and error categories use fixed allowed
sets; the error list contains at most four entries. The job writes files smaller
than 2,000,000 bytes.

Conservative bounds for compact UTF-8 JSON responses are **less than 2,000,000
bytes** for the complete analyst endpoint, **4,500 bytes** for one compact object,
and **54,180 bytes** for 12 attached compact objects including their
`analyst_test` member names and separators. These bounds account for four-byte
Unicode characters and the largest accepted finite integers; unrelated report
fields are outside the analyst contribution bound.

The reader caches
parsing by file mtime, so repeated polls need one filesystem `stat`, and runs reads
in `asyncio.to_thread` with a 150-millisecond timeout. Overlapping or timed-out
reads share the same pending worker until it finishes. It adds `stale: true` after
48 hours without recalculating. Track records, weekly Telegram messages and the
`evidence_hunting` readiness item use this same reader and omit the analyst test
when unavailable. These paths perform no analyst-test computation, database work,
or logging. Historical weekly report dates and trading statistics are unchanged.

`GET /api/v2/settings` returns the v2 configuration object directly (`V2Config.model_dump(mode="json")`): `enabled`, `fractional_shares`, allocation percentages, `flatten_legacy_on_launch`, `live_confirmed`, `sec_user_agent`, `sec_cik_fallbacks`, and the `hold`, `hunt`, `crypto_swing` configuration dictionaries. It does not read environment variables, credentials, or keyring values.

Hunting's `v2.hunt.learning_period` defaults to `false`; `v2.hunt.learning_target_open` defaults to `5` and must be between `1` and `v2.hunt.max_open_theses`, inclusive. These settings are read from `DATA_DIR/config.yaml` during `SystemBootstrap.initialize()` and passed to the analyst when it is constructed; configuration changes require a restart. When enabled, one paragraph is appended only to the analyst's decision prompt, encouraging evidence gathering with small, honestly rated ideas. Its fixed-limits JSON includes `learning_target_open` and `open_and_waiting_theses`, the current combined count of waiting, pending-entry, open and closing ideas. The existing prompt is unchanged when disabled. The setting does not change validation, per-run or open-idea limits, sizing, minimum holding time, pauses, reviews, closing rules or spend limits.

`GET /api/judge-runs` returns Hunting analyst runs newest first. The live dashboard and the mirror's read-only saved copy use the same response shape:

```json
{
  "id": 42,
  "at": "2026-11-25T16:00:00+00:00",
  "ok": true,
  "cost_usd": 0.12,
  "usage": {"input_tokens": 1200, "web_search_requests": 3, "learning_period": false},
  "learning_period": false,
  "error": null,
  "brief": "Original research notes, including any markdown, remain unchanged.",
  "briefing": {
    "headline": "Orders are improving, but risks remain.",
    "mood": "mixed",
    "moving": [{"symbols": [{"symbol": "AAA", "listed": true}], "direction": "up", "why": "More customers placed orders."}],
    "calendar": [{"date": "2026-12-01", "event": "Factory report", "if_good": "Stronger orders may support shares.", "if_bad": "Slower orders may weigh on shares."}],
    "watching": [{"title": "Factory demand", "symbols": [], "stance": "watch", "note": "Waiting for the report."}],
    "caveats": ["The latest report is not available."]
  },
  "briefing_error": null,
  "ideas_proposed": 5,
  "ideas_opened": 1,
  "ideas_rejected": 3,
  "reviews": 2,
  "web_searches": 3,
  "duration_seconds": 1.25,
  "error_class": null
}
```

The example abbreviates `usage`, which retains provider token counters and the saved briefing/count metadata. `briefing` is display-only plain text derived from the analyst's existing research and context; only `new_theses` and `reviews` influence trading. `headline` has at most 160 characters; `mood` is `calm`, `mixed`, or `nervous`. There are at most six `moving` items (one to four symbols, `up` or `down`, and a 200-character `why`), six `calendar` events sorted by ISO date (80-character `event`, 160-character `if_good` and `if_bad`), eight `watching` stories (80-character `title`, zero to six symbols, `candidate`/`watch`/`avoid` stance, and 240-character `note`), and four 160-character caveats. Strings contain no markdown or links. Symbol entries are uppercase plain tickers with `listed` indicating membership in Hunting's stock list when the analyst result was validated; malformed tickers are dropped.

Missing or invalid briefings return `briefing: null` with a short `briefing_error` for newly validated runs; the trading decision still proceeds. Old runs without briefing metadata return both fields as null. `brief` remains the original research notes for audit. No database schema change is required: new metadata is stored in the existing run's JSON `usage`.

Every newly saved analyst attempt, including a failed attempt, records `usage.learning_period` as `true` or `false`. `GET /api/judge-runs` also exposes it as top-level `learning_period`; missing or non-boolean historical values return `null`. Each idea in `GET /api/theses` and `GET /api/theses/{id}` exposes the same top-level field from its proposing run, identified by the idea's stored `run_id`. A later review or the current configuration never replaces that provenance. Ideas without a proposing run, or whose proposing run lacks valid metadata, return `learning_period: null`. Existing records are not rewritten.

Hunting stores newly written owner-facing text as plain text without markdown formatting or link destinations. `story`, `trigger`, `proven_wrong_if`, scenario descriptions, review reasons, `market_view`, and briefing explanations (`why`, `if_good`, `if_bad`, `note`, and caveats) retain real line breaks between paragraphs and list items, with one item per line and list markers removed. Three or more consecutive line breaks normalize to one blank line between paragraphs. Titles, pick reasons, the briefing headline, and calendar event labels remain single-line; a line break becomes a space rather than joining words. Existing length limits still apply. The requested title length of about 70 characters is a writing instruction; the existing 120-character validation limit is unchanged. Scenario names and review scenario references are routing keys and keep their existing normalization: control characters, including line breaks, are removed and punctuation is preserved, so reviews still match historical keys. Existing stored ideas and original research notes are not rewritten, and already-lost line breaks are not reconstructed.

Each newly parsed decision records a per-proposal language audit in the existing `judge_runs.usage` JSON, before semantic validation:

```json
{"idea_language": [
  {"proposal_index": 0, "title": "Software shares may recover", "plain_language_flags": ["rsi", "print"]},
  {"proposal_index": 1, "title": "Stronger orders may lift suppliers", "plain_language_flags": []}
]}
```

`proposal_index` is the zero-based position in the parsed decision, so duplicate titles remain distinguishable and proposals later rejected by trading validation retain their audit. Each `plain_language_flags` is a list of unique lowercase terms in fixed-list order, empty when clean. Historical runs without this metadata remain unchanged. The pure check examines idea titles, stories, triggers, proven-wrong conditions, scenario names and descriptions, and every pick reason; it excludes ticker fields, private research notes and run-wide briefing text. Its fixed list is `RSI`, `MACD`, `pct_b`, `Bollinger`, `UT Bot`, `beta`, `multiple`, `re-rate`, `de-rate`, `print`, `guide`, `capex`, `bp`, `bps`, `mean-revert`, `capitulation`, `overhang`, and `oversold`. Matches are case-insensitive whole terms, including numeric basis-point units such as `50bp` and `25bps`, without matching terms inside other words. This lexical check also flags terms explained in the same sentence; it does not judge whether an explanation is sufficient. Flags never reject, rewrite, size or trade an idea.

Both `GET /api/theses` and `GET /api/theses/{id}` include top-level `jargon: ["rsi", "print"]` (or `[]`) per idea, computed by the same check from its stored proposal. This also works for historical ideas without writing back to storage. A run's audit describes the parsed proposal before validation; an API idea's list describes its saved text after the existing validation and truncation.

`ideas_proposed` counts proposals before semantic validation. `ideas_opened` counts linked ideas that actually opened, including ideas subsequently closed; waiting ideas do not count. `ideas_rejected` adds whole proposals rejected during analyst validation, proposals declined before creation during execution (such as duplicates or the per-run cap), and linked ideas subsequently rejected. It excludes rejected reviews and unrelated older ideas, and can increase as pending ideas finish. `reviews` counts validated reviews, `web_searches` counts billed search requests, and `duration_seconds` measures the analyst call through validation, excluding later trade execution. Unavailable historical counts and durations are null; newly recorded known-empty counts are zero. `error_class` is the saved analyst error category or null. The raw `error`, `usage`, `cost_usd`, and other existing fields remain available.

`GET /api/theses` and `GET /api/theses/{id}` add these top-level fields to open theses:

```json
{"marked_return_pct": 14.5455, "benchmark_return_pct": 5.0, "relative_pts": 9.5455}
```

`marked_return_pct` is the return **so far** of the thesis's remaining holdings: sum of current market values divided by sum of remaining average-fill costs, minus one, multiplied by 100. Purchases update each symbol's average fill cost; partial sales reduce its cost basis proportionally. Realized sale proceeds, fees, and fully exited symbols are excluded. Per-thesis fill events preserve ownership when theses share a symbol.

New ideas store `benchmark_symbols: ["SPY"]` (or the configured benchmark symbol). Closed-thesis scoring compares adjusted daily closes over the same entry and exit dates. Existing stored benchmark values remain readable. For an open thesis, opening benchmark prices are the exact daily closes on its entry date in US/Eastern. Current holdings and benchmark ending prices come from **one latest-quote request**, so both comparisons share the requested quote snapshot; the provider does not supply trade timestamps, so these quotes cannot be claimed to be simultaneous trades or an exact dated close. If a holding quote is missing, both comparisons instead use the latest dated hunt close snapshot, never a mixture of fresh and old ending prices. A snapshot older than a thesis fill is rejected. Missing holding prices make all three fields null; missing opening history or benchmark members makes `benchmark_return_pct` and `relative_pts` null while a valid marked return remains available. Provider failures use these null/fallback rules instead of failing the read endpoint.

Thesis API objects also expose the current `expected_gain_pct` (null for an old idea without a target), `target_reached` (boolean), `target_reached_symbols`, and `position_gains`. New proposals require a target greater than 0 and at most 300 percent. `target_reached` marks an idea for the next analyst review when an open stock has reached that target; it remains set until a valid renewal or the reached stock is sold. A valid renewal changes the current target without resetting lifetime highs. Example closed-position fields:

```json
{
  "expected_gain_pct": 15.0,
  "target_reached": false,
  "target_reached_symbols": [],
  "position_gains": [
    {"symbol": "AAPL", "quantity": 0.0, "current_gain_pct": null,
     "highest_gain_pct": 19.5, "close_gain_pct": 16.0,
     "avg_cost": 100.0, "value": 0.0}
  ]
}
```

`highest_gain_pct` is the highest observed price gain since entry, using the sleeve's run prices, saved daily closes and sale fills, rather than every intraday trade. `current_gain_pct` is the most recently observed gain while shares remain, otherwise null; `quantity` is the remaining shares. `close_gain_pct` is null until that stock is fully sold, then compares its quantity-weighted sale price with its quantity-weighted entry price. These gains exclude fees and use percentages, unlike the existing fractional `score.return`, `score.benchmark_return` and `score.excess` fields. Closed idea objects retain `position_gains` at the top level, and their stored `score.position_gains` contains the same per-stock records, including highest and closing gains. Empty or old records return an empty list or null unavailable fields without requiring migration. A target sale has close reason `expected_gain_reached` ("expected gain reached, not renewed").

Both thesis read endpoints also enrich each top-level `position_gains` entry
with `avg_cost` and `value`. `avg_cost` is the quantity-weighted price of that
idea's recorded purchases in the stock, using the same lifetime entry basis as
its gain marks and excluding fees. For an open idea with a valid existing marked
valuation, `value` is remaining quantity times the price already selected by
that calculation, including its recorded-close fallback. It is null when that
valuation is unavailable and zero when no shares remain. These fields require
no additional provider calls, do not derive prices from gain percentages, and
do not update gain marks, targets or stored closed scores. The thesis endpoint's
fresh-first price selection is unchanged; `/api/v2/hunt` instead prefers
recorded closes and reconciles costs to the ledger, so the two views can have
different values or cost bases for the same stock.

Write responses:

```text
POST /api/v2/pause                 {"state":"paused"}
POST /api/v2/resume                {"state":"running"}
POST /api/v2/sleeves/hold/pause     {"name":"hold","state":"paused","state_reason":"manual"}
POST /api/v2/sleeves/hold/resume    {"name":"hold","state":"active","state_reason":"","value":60000.0}
```

`hunt` and `crypto` use the same sleeve response shape. Resume's value is the fresh valuation used to reset the peak. Successful resumes and targets that are already active return HTTP 200. For both global and sleeve resume endpoints, a failed resume returns HTTP 503, a superseded resume returns HTTP 409, and a resume still in progress returns HTTP 503. These errors return `{"detail":"<plain explanation>"}`; a missing current price is one failure that preserves the paused state.

Pause endpoints return HTTP 200 when buying is paused, including while saving is incomplete. An unsaved or still-in-progress pause includes `"persistent":false` and a plain `detail` explaining its status; the pause remains in effect while saving is retried. A successful pause does not report `superseded_by_pause: true`.

Write routes require a socket client of exactly `127.0.0.1` or `::1`. If supplied, every Origin must be a valid HTTP(S) origin whose host is `localhost` or `127.0.0.1`; other clients/origins return 403. Forwarded headers do not authorize writes.

## Persistence

The original v2 views use existing tables. The owner-console and Readiness additions documented below create their named tables during normal database initialisation.

- Hold uses `events.source="v2-hold"`, `event_type="rebalance_snapshot"`, `headline=run_id`. JSON in `content_snippet` is `{date, run_id, selection:{targets,candidates,exits_off_list,notes}, report:{fills,unfilled,aborted_reason,value_before,value_after,first_purchase,cause_code}}`. Candidates retain `{symbol,weight_pct,roe,momentum,rank,flags,quality_better_than_pct,trend_better_than_pct}`; future rebalance and daily ranking snapshots save both factor percentiles directly from the shared selection calculation. Every non-dry-run monthly attempt is stored, including aborted/partial attempts. Dry runs and daily off-list checks do not replace the monthly selection.
- Hold also stores one successful `ranking_snapshot` per New York calendar date, with `headline=YYYY-MM-DD`, `acted_on=true`, and JSON `{date, selection}`. A background dry run is eligible after trading or outside market hours, including weekends, only with an initialised ledger, Hold enabled, and the engine not stopping. Real rebalance, off-list, and recovery passes skip it. An aborted/empty/failed attempt retries no sooner than 30 minutes after completion; cancellation also counts as a failed attempt. Retry timing is in memory; successful date markers are durable. The next cycle cancels any unfinished ranking task and releases Hold's lock before trading; shutdown also cancels it. Existing successful off-list behavior continues unchanged, but that pass cannot collect a ranking. Dry-run recovery, reconciliation and planning perform no order or ledger writes; only the successful ranking event is newly persisted. Existing market/fundamental-data cache writes can still occur during dry-run reads.
- Crypto extends existing `events.source="v2-crypto"`, `event_type="state"` JSON to `{missing,prices,date,universe:[{pair,state,days_since_flip,volume_rank}]}`. `daily_report` keeps `{date,ran,attempts,sells,buys,skipped,universe_skipped,aborted_reason}`. Each attempt stores fresh state and report, including failures. The single `daily_run` claim per UTC date now stores JSON `{attempts,last_attempt_at,status,has_fills}`; `status` is `running`, `aborted`, or `completed`. Claiming an attempt is atomic, and final claim status, state, and report are committed together. Actual crypto buy/sell ledger transactions also prevent retries, including when a fill committed before reporting failed.
- Manual/global and automatic sleeve transitions use `events.source="v2-controls"` and `sleeve_paused`, `sleeve_resumed`, `global_paused`, or `global_resumed`. Sleeve events are committed with their account mutation. Launch activity is derived from the earliest ledger `started_at`, supporting pre-existing ledgers.

`crypto_swing.retry_minutes` defaults to 30 and `max_attempts_per_day` to 6 (both positive integers). The normal engine loop retries only explicitly aborted, fill-free runs after the interval from `last_attempt_at`, up to the limit. Completed days and days with any recorded fill are never repeated. Running or unrecognizable claims stay blocked conservatively. A pre-change literal `claimed before fills` claim is read as attempt 1 using its same-day `daily_report` and original claim timestamp (report timestamp is a fallback); an aborted, fill-free report can retry without a migration. An old claim with no trustworthy report stays blocked. Notifications report the first failure, a successful retry (`recovered on attempt N`), and exhaustion, suppressing intermediate failures. A retry uses the same closed daily signal bar but executes at the price available at retry time, later than the study's next-open fill.

## Calculation and empty-state choices

1. Overview performance uses the latest recorded daily value. Before any daily record, both `GET /api/sleeves` and `GET /api/v2/overview` value a sleeve as cash plus current quantities multiplied by complete latest position prices, using the stock or crypto provider as appropriate. If any holding price is unavailable or invalid, the sleeve value is null, never a zero or cash-only approximation. An empty sleeve retains its cash value. Individual overview sleeve returns and drawdown stay null until daily history exists. Returns since launch use initial funded budgets. Drawdown is a positive drop from the persisted peak. Comparisons follow the same-close and null rules in the overview contract above.
2. Total day change uses the last two complete, date-aligned daily totals. Total return since start is available whenever total value and positive initial funding are known; unused cash allocations do not suppress it. Individual sleeve performance still requires daily history. Sparklines contain the last 60 recorded values.
3. Monthly returns use the starting budget for the first month and the previous recorded close thereafter, identified by `from`. Maximum drawdown includes that baseline and the month's running peaks. First-month comparisons follow the reading-count and `benchmark_from` rules above. Crypto benchmark/BTC metadata marked incomplete produces null comparisons.
4. Next rebalance is the first trading day of the current month until the engine's completion marker exists, then the first trading day of the next month. An incomplete mid-month rebalance therefore shows its overdue scheduled date. The existing US market calendar is reused.
5. Position valuations prefer the most recent stored daily price snapshot; missing symbols fall back to the stock or crypto price provider with a 60-second per-app cache, including failed lookups. Missing prices remain null. Position weight includes sleeve cash in the denominator; ranking weight is the source selection weight. ROE and momentum retain their existing fractional units, while fields ending `_pct` are percentage points. Existing weekly reports also retain fractional return/hit-rate fields.

Crypto flip age counts closed daily bars since the last observed bull/bear transition in available indicator history; it is null when no transition is observable. Missing coin data gives null state/age. Volume rank follows the current universe's trailing 30-day quote-volume ordering. Global pause remains an in-memory flag, as with Telegram, and works without Telegram configured; sleeve pause/peak state is durable.

Activity counts distinct orders, combining partial fills. Snapshot/order-plan mappings recover run identities; historical hashed orders without run metadata fall back to the original intent date. Closed/rejected lifecycle sentences include their recorded reason. Stored thesis lifecycle rejections are included; pre-creation proposal validation failures have no existing lifecycle row.

## Owner console: daily history, requests and decisions

These additions use the existing access middleware and v2/initialised-ledger checks. All timestamps below are ISO 8601 UTC strings. Text is plain text, not HTML; clients must render it as text. This section supersedes the earlier statement that this dashboard requires no new tables: `owner_requests`, `decisions`, and `operator_notes` are created by the normal database initialisation.

`GET /api/v2/today?date=YYYY-MM-DD` uses calendar midnight in `TelegramConfig.timezone` (default `Asia/Riyadh`), not the Telegram command replies' 08:00 reporting window. Omitting `date` selects today in that timezone; invalid dates return 422. Items are newest first, with `kind` in `trade`, `job`, `problem`, `fixed`, `pause`, `resume`, `request`, `decision`, `start`, `stop`, `restart`; `severity` is `info`, `good`, `warn`, or `alarm`. `strategy` is `hold`, `hunting`, `crypto`, `system`, `money`, or null when the item has no strategy. `detail` is a plain string and can contain newlines. Decision detail includes what changed, why, and optional evidence. Requests appear at creation, including ones subsequently completed or cancelled; completing one does not add an invented trade/job event.

A stop followed by a start less than five minutes later becomes one `kind: restart`, `severity: info` item at the start time, including when the pair crosses owner-local midnight. A gap under one minute reads `The bot restarted (was off for under a minute)`; longer merged gaps name their elapsed minutes. Gaps of five minutes or more retain separate stop/start items. Resolved problems use `Problem fixed: <the problem's own plain title>`, falling back to `an earlier problem is resolved` only when no title exists.

The summary keys are:

- `value_start`, `value_end`, `change`, `change_pct`: totals built from each strategy's boundary values and their difference. Today's ending value uses the same price adapter and overview projection as `/api/v2/overview`, including its preference for the latest saved value and its cash valuation for an unused strategy. For a past stock trading day the ending value uses that day's saved close; a non-trading day can carry the previous close. Start of day means the previous saved close of that strategy, with the Crypto dating exception below. On launch day, no prior saved close means the starting value is the launch budget, including for Crypto if its first same-day row already includes fees. If a boundary has no saved value and the ledger proves the strategy held no positions then, its value is its reconstructed cash. The replay starts from the launch budget and includes incremental purchases, sales, and fees strictly before owner-local midnight (the next midnight for an ending value); quantity adjustments change holdings without moving cash. Later trades do not change an earlier boundary. A replay that cannot reconcile with the recorded cash and positions remains unknown. A day before launch is unknown. Changes are null unless both values are known for every strategy; a nonpositive starting value makes the percentage null.
- `start_is_launch`, `end_is_carried`: booleans identifying a launch-budget baseline or a historical ending value carried from an earlier stock close. `value_note` appears when a required value is missing, with a short machine-readable reason such as `prices_unavailable` or `no_close_yet`.
- `strategies`: three entries, ordered Hold, Hunting, Crypto, each containing `strategy` (`hold`, `hunting`, or `crypto`), `value_start`, `value_end`, `change`, `change_pct`, `state` (`active`, `paused`, or `off`), `start_is_launch`, `end_is_carried`, `from_cash`, and an optional `value_note`. `from_cash` is true when the cash-only ledger fallback supplies either boundary; it is false when saved values, the launch baseline, or today's overview alone supply the values. A strategy holding positions without a saved close or available current price stays null with its existing `value_note`. Each entry uses its own saved dates; strategy state describes its current availability, including on a historical page.
- `orders`: distinct filled order IDs during the local day, combining incremental partial fills. Saved report fills are a fallback only when the order has no ledger transaction; old records without an order ID use the available fill/run identity. Pending or rejected orders without fills are not counted.
- `jobs_ran`, `jobs_failed`: recorded Hold rebalance/halal checks, Crypto nightly checks, and Hunting AI runs. Each saved attempt is retained, so a failed check followed by a successful retry counts as two jobs and one failure. A receipt with fills has `kind: trade`; it still counts as one job. Failure means the saved report has an abort or unfilled remainder, or the saved AI run failed. A no-trade Crypto report does not prove how many coins were examined, so its title omits that number.
- `problems_opened`, `problems_fixed`: the corresponding events inside that local day. New notification-centre lifecycle records preserve repeated episodes and starts/stops. Historical fallback uses only timestamps actually present in the old problem/notification state; it cannot recover overwritten old episodes.
- `requests_open`: the current open-request count, including when viewing a past day.

`operator_note` is `{written_at,text,author}` for the requested owner-local date, or null. `author` is `auto` or `manual`; notes saved before authorship was recorded are `manual`. `checks` is the stored list of `{key,title,title_failed,ok,detail}` for that day, or null before the daily operator runs. `ok` is true when a check passed, false when it needs attention, or null when it did not apply or there is no recorded result. `title` states the passing condition; `title_failed` describes the failing state and should be displayed when `ok` is false. For older saved checks without `title_failed`, the API returns `title` as its fallback without changing the stored record. The daily review's fallback note and model facts also include the failing wording. Check keys are `bot_up`, `jobs_ran`, `records_match`, `problems`, `safety`, `spend`, and `backup`.

`next` is an array of `{job,strategy,title,at}` computed relative to the actual request time, including for historical views. Jobs are `hold_rebalance`, `halal_check`, `crypto_check`, `hunting_run`, and `daily_summary`; disabled strategies are omitted. These are nominal scheduled slots, not promises about retries, pause state, or provider readiness. Hold's pending monthly rebalance retains its existing overdue first-trading-day date until a completion marker exists. An incomplete halal check retains today's 10:00 New York slot while that session is still open. Other slots use the existing market calendar, configured Hunting times before that session's close, Crypto's configured `run_after_utc` (default 00:05), and configured owner-local summary time. The daily operator shares this schedule calculation, including early market closes, and also checks the 03:30 owner-local backup. The array is ordered by scheduled timestamp.

Hold and Hunting saved rows dated D belong to trading day D as its ending value and become the next day's starting value, even when the New York close is midnight in Riyadh. Crypto's nightly run stores its current UTC run date after fills and valuation (normally just after 00:00 UTC; retries may be later), so row D is the starting value for owner day D and row D+1 is its historical ending value (today uses the overview value, and launch uses the funding baseline described above).

Ledger accounts, positions, fills and run metadata are read in one explicit deferred SQLite snapshot. Timeline timestamps remain actual UTC instants grouped by the owner's timezone, except stock orders and jobs carrying an explicit trading date/run date D can remain under D when recorded on owner date D+1, from midnight through the New York session close for D+1; older recovery fills and facts without that metadata use their timestamp. Problems, requests and decisions always use their timestamp. Timeline grouping and report coverage use the same day selection, so a later recovery report cannot erase an earlier day's partial fills. When an old fill has no order ID, its available identity is strategy, run calendar date (New York for Hold, UTC for Crypto), symbol and side; this combines incremental legacy fills and their report fallback without merging different dates.

The launch day includes one funded `kind: start` item, for example `Bot launched with $129,645 across three strategies`. An explicit launch record is preferred; otherwise the earliest strategy start time and saved launch budgets supply the date and amount. Notification startup records do not establish the trading launch date.

This is the actual response from `tests/test_console.py::seed_today_example` at `2026-11-26T18:00:00+00:00`. Three partial fills represent two orders; saved Hold values and unused Hunting/Crypto cash give a total of $1,000 at the previous close and $1,015 using the overview projection:

```json
{
  "date": "2026-11-26",
  "is_today": true,
  "timezone": "Asia/Riyadh",
  "summary": {
    "value_start": 1000.0,
    "value_end": 1015.0,
    "change": 15.0,
    "change_pct": 1.4999999999999902,
    "strategies": [
      {"strategy":"hold","value_start":600.0,"value_end":615.0,"change":15.0,"change_pct":2.499999999999991,"state":"active","start_is_launch":false,"end_is_carried":false,"from_cash":false},
      {"strategy":"hunting","value_start":250.0,"value_end":250.0,"change":0.0,"change_pct":0.0,"state":"off","start_is_launch":false,"end_is_carried":false,"from_cash":true},
      {"strategy":"crypto","value_start":150.0,"value_end":150.0,"change":0.0,"change_pct":0.0,"state":"active","start_is_launch":false,"end_is_carried":false,"from_cash":true}
    ],
    "start_is_launch": false,
    "end_is_carried": false,
    "orders": 2,
    "jobs_ran": 2,
    "jobs_failed": 0,
    "problems_opened": 1,
    "problems_fixed": 1,
    "requests_open": 1
  },
  "items": [
    {"at":"2026-11-26T16:00:00+00:00","kind":"request","strategy":null,"title":"Needs you: Confirm account access","detail":"Open Alpaca once.","severity":"warn"},
    {"at":"2026-11-26T15:00:00+00:00","kind":"decision","strategy":"hold","title":"Keep the schedule","detail":"The next check stays scheduled.\nWhy: Prices are loading again.","severity":"info"},
    {"at":"2026-11-26T14:00:00+00:00","kind":"resume","strategy":null,"title":"All buying resumed","detail":"","severity":"good"},
    {"at":"2026-11-26T13:00:00+00:00","kind":"pause","strategy":null,"title":"All buying paused","detail":"","severity":"warn"},
    {"at":"2026-11-26T12:00:00+00:00","kind":"fixed","strategy":"hold","title":"Problem fixed: prices were unavailable","detail":"","severity":"good"},
    {"at":"2026-11-26T11:00:00+00:00","kind":"problem","strategy":"hold","title":"Problem: stock prices won't load","detail":"","severity":"warn"},
    {"at":"2026-11-26T10:00:00+00:00","kind":"job","strategy":"crypto","title":"Crypto finished its nightly check, bought nothing","detail":"","severity":"info"},
    {"at":"2026-11-26T09:00:00+00:00","kind":"trade","strategy":"hold","title":"Hold bought 2 stocks","detail":"","severity":"good"}
  ],
  "checks": null,
  "operator_note": {"written_at":"2026-11-26T17:00:00+00:00","text":"The price interruption is fixed.","author":"manual"},
  "next": [
    {"job":"hold_rebalance","strategy":"hold","title":"Hold monthly rebalance","at":"2026-11-02T15:00:00+00:00"},
    {"job":"crypto_check","strategy":"crypto","title":"Crypto nightly check","at":"2026-11-27T00:05:00+00:00"},
    {"job":"daily_summary","strategy":null,"title":"Daily summary","at":"2026-11-27T05:00:00+00:00"},
    {"job":"halal_check","strategy":"hold","title":"Hold halal check","at":"2026-11-27T15:00:00+00:00"}
  ]
}
```

`GET /api/v2/requests?status=open|all` defaults to `open` and returns a top-level array, newest creation first. Each row has this shape:

```json
{"id":1,"key":null,"created_at":"2026-11-26T16:00:00+00:00","source":"operator","urgency":"normal","title":"Confirm account access","detail":"Open Alpaca once.","steps":[],"status":"open","done_at":null,"done_via":null,"announced_at":null}
```

`POST /api/v2/requests/{id}/done` returns that row with `status: done`, the completion timestamp, and `done_via: dashboard`. Unknown IDs return 404. Repeating the request returns the existing terminal row unchanged, including when it was cancelled. Existing local-write and optional control-token checks apply. `done_via` is `dashboard`, `telegram`, `operator`, or `auto`; status is `open`, `done`, or `cancelled`.

`GET /api/v2/decisions?limit=30&before_id=42` returns a top-level array ordered by decreasing ID. `limit` accepts 0–500; `before_id` is an exclusive positive ID cursor. Each row is `{id,at,area,title,what,why,evidence,author}`, with `area` in `hold`, `hunting`, `crypto`, `system`, `money`, empty evidence represented by `""`, and default author `operator`. The daily timeline reads all decisions in the selected day independently of this pagination limit.

`GET /api/v2/system` retains existing fields and adds:

```json
{"backup":{"last_at":"2026-11-26T00:30:00+00:00","count":1,"last_error":null,"location":"bot"},"requests_open":1}
```

`last_at` is the newest retained local backup's modification timestamp, `count` is the number of retained daily backup files, and `last_error` is a short plain failure description or null. `location: bot` inventories the running bot's configured `<data>/backups/`; `location: mirror` inventories the local mirror's `<mirror data>/daily/`, independently of its currently loaded immutable snapshot and any copied bot backup error. With no backups, `last_at` is null and `count` is zero. The legacy `/api/system` response is unchanged.

## Operator writes and retained backups

`python -m mrmrktkt.ops` uses `--data PATH`, otherwise `MRMRKTKT_DATA`, otherwise `~/.mrmrktkt`, exactly like the application entry point. It opens SQLite without starting engines, brokers or Telegram. Supported subcommands are `request add`, `request done ID`, `request cancel ID`, `request list`, `decision add`, `decision list`, `note set`, `backup now`, and `operator run --day YYYY-MM-DD [--no-model]`. The operator command prints the checks and note as JSON; `--no-model` guarantees a local template review without an API call. Other mutation commands print one short confirmation line; list commands print one short line per record (or a one-line empty result).

All console text is cleaned before storage: Unicode control/format/surrogate characters are removed and whitespace is normalized to spaces. Request titles are limited to 80 characters; decision titles to 100; detail, what, why, evidence and note text to 4,000; each step to 200 with at most 20 steps; keys to 200; authors to 80. Text remains literal plain text. A key updates an existing open request in place without resetting its creation or announcement timestamp. Completing or cancelling it releases the globally unique key by setting it to null, preserving the old row while allowing a later episode. A bot condition that remains unresolved recreates its request after a manual completion; clearing the condition completes its current request with `done_via: auto`.

The daily operator is opt-in under `v2.operator`: `enabled: false`, `run_time: "07:30"` in `telegram.timezone`, `model: "claude-sonnet-5-5"`, `effort: "medium"`, `daily_spend_cap_usd: 1.5`, `input_usd_per_mtok: 3.0`, `output_usd_per_mtok: 15.0`, and `max_note_chars: 700` (at most 4,000). Price settings estimate the spending limit; they do not change provider prices. Its clock runs on weekends and holidays too. When the bot starts after the configured time, it reviews yesterday that same owner-calendar day. It does not backfill older days automatically. A durable `v2-operator` / `daily_run` event claims each review date atomically with its checks and fallback note, so concurrent calls and restarts cannot repeat the model call. A failed or interrupted model leaves the saved checks and template review usable. The run records its model and estimated cost without credentials or raw provider errors. Checks and note authorship use existing event records; there is no schema change.

Only fixed checks create or close owner requests. The review model receives saved facts with no tools, no Hunting stories or reasons, and no permission to change the bot. Its text is cleaned, stripped of links, and limited to the configured length. A manual note is always protected inside the same SQLite write transaction as the automated note, including one saved before that day ended. Notes without a recognised authorship record count as manual. An automatic note can replace only an earlier automatic note; `note set` records `manual` authorship. The daily summary appends the first sentence of yesterday's note when one exists.

The notification clock takes one verified SQLite backup per owner-local day after 03:30, even on closed-market days. `backup now` uses the same SQLite backup API and integrity check. The destination is `<data>/backups/mrmrktkt-YYYYMMDD.db`; another successful backup that day replaces it. The newest 30 daily files remain. A failure opens one notification problem and retries no sooner than the next hour; recovery closes it. No backup, or a newest backup older than 48 hours, creates an owner request. Backup failures expose a fixed plain description rather than raw filesystem errors.

After a successful mirror publish, `scripts/mirror_sync.py` also saves `<mirror data>/daily/mrmrktkt-YYYYMMDD.db`, replacing that day's earlier success and retaining the newest 30 dates. Its calendar uses the mirrored configuration's Telegram timezone, with `Asia/Riyadh` as fallback. This retained copy is separate from the bot computer's local backups.

## Readiness

`GET /api/v2/readiness` reads saved facts, without fetching prices, contacting an account, running an analyst, or writing computed results. It uses the existing v2-enabled and initialised-ledger checks. Its response has this shape (items below are abbreviated):

```json
{
  "as_of": "2026-11-27T12:00:00+00:00",
  "window_days": 14,
  "groups": [
    {"key": "machine", "title": "The bot as a machine", "items": [
      {"key": "uptime", "group": "machine", "title": "The bot stayed running",
       "state": "not_yet", "detail": "No full day checked yet. The bot has 0 days of history.",
       "progress": {"have": 0, "need": 14}, "source": "computed"}
    ]},
    {"key": "strategies", "title": "The paper record", "items": []},
    {"key": "evidence", "title": "The evidence", "items": []},
    {"key": "owner", "title": "Your part", "items": []}
  ],
  "counts": {"done": 0, "not_yet": 12, "attention": 0},
  "disclaimer": "These are facts about the bot and its paper record. They are not advice and do not predict profit."
}
```

All four groups are always present in that order. Each item has `key`, `group`, `title`, `state`, `detail`, `progress`, and `source`. States are `done`, `not_yet`, or `attention`; sources are `computed` or `manual`. Progress is an observed count and its requirement, or null. Manual items have null progress. Counts include both kinds of item. The original computed gates use at most 220 characters and one or two plain sentences. Dates use a day and short English month, with the year only when it differs from the request's owner-local year; saved copies use their saved request time. There is no overall score, readiness percentage or prediction. The existing Hunting evidence item can show the separately pre-registered analyst verdict described below.

If an owner-created `evidence_hunting` item already exists, its response is automatically computed from the analyst test above, including saved evidence when Hunting is currently disabled. Its existing title, group and ordering are retained; `detail` shows the verdict and summary, `progress` shows purchased closed ideas out of 10, and `source` is `computed`. Its state is `done` only for `adds_value`, otherwise `not_yet`, including unavailable measurements. This summary may exceed the short details used by the original readiness gates. No new item is invented and the stored manual row is not changed. The separate `hunting_record` quantity requirement remains unchanged. This evidence verdict is informational and cannot enable or disable trading.

The machine window contains the last 14 **complete** calendar days in `telegram.timezone`, excluding today, clipped to the first saved daily-check date. If there are no saved daily-check dates, it starts at the first saved daily value. Dates before records begin are not missing days; short-history details end with the number of days of history. The 14-day requirement remains unchanged. The newest saved `v2-operator` / `daily_checks` event for each day supplies its results. Unknown or inapplicable results are not failures. Missing history and disabled strategies return `not_yet` with an explanation.

| Group | Key | Requirement |
| --- | --- | --- |
| machine | `uptime` | Passing `bot_up` checks on all 14 days; a recorded failure needs attention. |
| machine | `daily_checks` | 14 days with at least one applicable check and every applicable check passed; a failure in the last 3 days needs attention. Progress counts fully passing days out of 14; detail may also count individual checks. |
| machine | `records_match` | Passing account comparisons on all 14 days; any saved daily mismatch needs attention. |
| machine | `backups` | A retained daily backup for each of the 14 days. |
| machine | `problems` | No saved problem episode remained unresolved for more than 24 hours during the window, including episodes later resolved. |
| strategies | `hold_rebalances` | Two distinct monthly rebalances with saved successful reports and no aborted or unfilled attempt since launch; detail summarizes the completed count and latest date, plus the next scheduled date or latest incomplete attempt. |
| strategies | `hold_record` | At least 30 days of saved record; detail gives days live, launch return, available halal-market comparison, and worst saved drop. This is a duration gate, not a judgment about returns. |
| strategies | `hunting_runs` | Successful analyst runs on at least 15 trading days and in at least 90% of observable scheduled slots. |
| strategies | `hunting_record` | At least 10 opened ideas subsequently closed; detail gives counts, saved S&P 500 comparisons, and total recorded analyst cost. |
| strategies | `crypto_checks` | 20 distinct successful nightly run dates with saved real paper-account comparisons. |
| strategies | `crypto_orders` | At least one real paper buy and sell with durable terminal intents, corresponding ledger fills, and a subsequent matching account comparison. |
| strategies | `safety` | No current safety pause and no safety-pause interval overlapping the recent 14-day window. Manual pauses do not fail this gate. |

Manual items are the only rows stored in the new `readiness_items` table, created during normal database initialisation. Its columns are `key` (primary key), `grp`, `title`, `state`, `detail`, `sort`, `source`, and `updated_at`. Group/state constraints validate their allowed values; `source` is constrained to `manual`. The twelve computed keys are reserved and cannot be created, updated, or removed through the manual commands.

```bash
python -m mrmrktkt.ops readiness set --key review-budget --group owner --title "Review the real-money budget" --state not_yet --detail "Write down the maximum amount." --sort 10
python -m mrmrktkt.ops readiness list
python -m mrmrktkt.ops readiness remove --key review-budget
```

`set` creates or replaces a manual item by key. It uses the existing plain-text cleaner: key limit 200, title limit 100, detail limit 600 characters. Detail defaults to empty and sort to 0. Sort accepts signed SQLite 64-bit integers. Items merge within their group by sort, then key; computed gates use 10, 20, and so on in the table's group order. `list` shows manual items in group/sort/key order; removing a missing manual key is harmless. These commands use the normal `--data` / `MRMRKTKT_DATA` resolution and do not start the bot.

Evidence interpretation:

- Backup coverage uses the dates in the existing retained file names, not file modification times. A missing day becomes `attention` once the retained history reaches the beginning of the window; a bot backup receipt from that period or 14 days of saved backup checks also establishes that history, so deleting old files cannot erase an established gap. Shorter history remains `not_yet`. A saved backup error also needs attention. The bot checks its `backups/` directory; the mirror checks its own retained `daily/` copies and labels them as mirror copies. Bot receipts cannot establish the mirror's separate local retention history.
- Problem and safety gates need 14 observed days or lifecycle recording established before the window to pass. Safety also requires the enabled strategies to have launched before the window. Problem episodes are paired by key and episode, with current problem rows supplying missing lifecycle timestamps. A resolved episode still needs attention if it remained open more than 24 hours during the window. Safety pauses that began before the window and remained active inside it also count; a later resume does not erase them. The live instance additionally honours an active in-memory safety pause while its durable save is pending; the mirror uses saved state only.
- Hold counts distinct calendar months since launch, not retries or duplicate completion receipts. A saved failed attempt remains visible even after recovery. The next scheduled date retains the existing engine completion-marker rules, including an overdue month. Record duration is the calendar span between the first and latest saved daily values and requires at least two saved values; an old launch date alone cannot establish 30 days of record. Days live separately uses the owner's calendar. Launch return uses the original budget. The halal-market return uses the first and last saved closes from `SleeveMonitor.summaries()`; detail names those dates and explicitly says when a same-period comparison from launch is unavailable. The monitor is constructed without market-data providers for this endpoint.
- Hunting has no saved enable timestamp or historical schedule configuration. Coverage therefore begins with the first saved analyst run and uses the current configured New York slots, trading calendar, and early closes, counting each due slot once. Detail discloses the observable starting date. Only ideas that actually opened and later closed count toward ten. S&P 500 comparisons require a stored entry plan identifying `SPY`; missing or different benchmark histories are reported separately. Analyst cost sums all saved judge-run costs, including unsuccessful attempts.
- Crypto reports alone do not identify execution mode. A nightly report must say it ran, have no abort or unfilled remainder, and have a saved real-account reconciliation on its UTC run date. The latest report and comparison for each date decide that date; a historical mismatching day needs attention. Orders additionally require terminal durable intent evidence, matching ledger quantities, gross value and fees, and a later account comparison whose latest result passes. Terminal partial fills count when their positive filled amount is booked; pending or simulated orders do not. A comparison before the fill cannot prove that fill was booked correctly. When reading a saved mirror snapshot, `as_of` and calendar calculations use its `copy_at`, so passage of wall-clock time does not manufacture new missing jobs.

## Crypto account panel (2026-11-26)

`GET /api/v2/crypto` adds `account`, which is null in simulated mode. In `alpaca_paper` mode its shape is:

```json
{
  "cash": 99500,
  "equity": 100050,
  "stale": false,
  "strategy_cash": 500,
  "strategy_value": 1050,
  "match": {
    "ok": false,
    "checked_at": "2026-11-26T00:05:00+00:00",
    "differences": [{"symbol": "BTC/USDT", "recorded": 0.01, "account": 0.012}]
  },
  "orders": [{
    "at": "2026-11-26T00:05:00+00:00",
    "symbol": "BTC/USDT",
    "side": "buy",
    "status": "filled",
    "quantity": 0.01,
    "price": 50000,
    "value": 500,
    "fee": 1.25,
    "note": ""
  }],
  "dust": [{"symbol": "ETH/USDT", "quantity": 0.00001, "value": 0.03}]
}
```

`cash` and `equity` describe the separate Alpaca paper account. Dashboard responses return cached figures immediately, with `stale: true` once they are 60 seconds old, or null figures before the first successful read. At most one background account refresh runs at a time, with its own 10-second deadline, separate SDK session and worker, and no SDK retries; it does not wait on or delay the order path. A failed refresh keeps the last good figures with `stale: true` and defers the next attempt for at least 60 seconds; an SDK read still running after the deadline also prevents overlapping refreshes. Account identifiers, credentials and raw SDK errors are never returned. `strategy_cash` comes from the Crypto ledger; `strategy_value` adds all recorded positions, including dust, at the same prices used for holdings. An unavailable required price makes `strategy_value` null.

`match` is the newest completed reconciliation attempt recorded by the executor, persisted as an `events` row with source `v2-crypto`, event type `account_reconciliation` and headline `crypto`, beside the sleeve's existing state events. It survives process restarts and daily state writes. `ok` is true for a complete match, false for observed quantity differences, and null before any check or when a read fails or a pending order prevents a complete check. `checked_at` is UTC, or null before any check. `differences` preserves the executor's quantity tolerances and lists observed differences only; this is a position comparison, not a comparison of account cash with strategy cash.

`orders` contains at most 20 real-account intents, newest order time first, joined to their ledger fills. Incremental fills are combined once per order; simulated ledger trades are excluded. Status is exactly `filled`, `partly filled`, `rejected`, `not sent`, or `waiting`. Fully filled status follows broker evidence, including when coin fees reduce the net quantity received. Terminal zero-fill cancellation/expiry is grouped under `not sent` with the explicit note `Cancelled without a fill`/`Expired without a fill`; this does not mean the broker never accepted that order. For fills, quantity and value are the net recorded quantities and their price-weighted value, and fee is their recorded total; an unbooked durable fill uses its saved booking. Before a fill, quantity is the requested quantity, execution price and fee are null, and value is the requested dollar notional when available. `note` is a plain explanation. `dust` lists positive ledger balances below the known order minimum using the same increment-aware rule that excludes them from holdings; unknown dust prices produce null values. Existing `execution` and `reserved_cash` fields are unchanged.
