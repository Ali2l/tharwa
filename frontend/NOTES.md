# Tharwa dashboard: notes

Merged design of the two previews (Aurora Bento skin and emotion, Terminal Pro instruments and rigour). Design system and rules: `DESIGN.md`.

## Run

See [Running and building](#running-and-building) below for this frontend's commands and fixture modes. Routes remain hash-based: `#/`, `#/hold`, `#/hunt`, `#/hunt/107`, `#/crypto`, `#/reports`, `#/system`, and the hidden `#/kit` reference.

## Libraries (exact versions)

react 19.3.1, react-dom 19.3.1, react-router-dom ^7.1, lightweight-charts 5.3.0 (Apache-2.0; chart attribution logo is switched off, keep its NOTICE if you ship it), motion 14.14.0, cmdk 1.1.1, @paper-design/shaders-react 0.0.82 (aurora shader; check its licence before commercial release), d3-array 3.2.5, d3-hierarchy 3.1.3, d3-scale 4.0.3, d3-shape 3.2.1. Build: vite 8.3.8 and @vitejs/plugin-react 6.3.0. Browser-capture tooling is not included in this frontend.

## Fonts (bundled, no network)

Bricolage Grotesque Variable (display numerals and headings), Geist Variable (text), Geist Mono Variable (all data figures). All SIL Open Font License 1.1, from `@fontsource-variable/*` 5.3.0, latin subset, emitted as local files under `dist/assets/`. Tabular figures everywhere.

## Real data, derived and built in

With no fixture parameter the dashboard reads the bot's own API (`api.js`, shapes in `docs/dashboard-v2-api.md`). Every figure falls in one of three groups.

**Real (straight from the API):** every value, cash amount, share, return since start, drop from peak, benchmark and relative figure, the daily history and each strategy's history, the since-launch intraday series (`GET /api/v2/intraday`), positions and their gains, the last rebalance and its fills, the 60-stock ranking with return on equity and momentum, the crypto coin list with trend states, the last crypto run (bought, sold, skipped, attempts, coins left out of the list), activity, monthly results with their `from` (`budget` or a close date), weekly reports, ideas, AI judge runs, health, settings, the market phase and the pause state.

**Derived in the browser (pure functions, no new data):**
- Value lines before ten daily closes: the intraday series (`valueSeries`, `src/data/series.js`); the line's last bar takes the saved close of its New York day, so the line ends on the headline figure.
- Dollars since start and the starting money: from the value and the return since start (`gainSinceStart`, `startValue` in `src/data/derive.js`), never from the first daily close.
- The hero's first figure (`dayFigure`, `dayLabel`): close against close ("Today" / "Last day · 26 Nov"); on day one the money the strategy started with ("Starting money"), because the launch day's move is the Since start figure again.
- Comparisons: shown from the second saved reading (`readings`, `comparisonKnown`); with one reading the page says "from next close" or "from next run". The Overview's "Against benchmark" is the total's change over the saved closes minus the API's total benchmark (both over the same closes; the API has no total relative figure).
- Indexed chart rows, drop from peak and spreads (`performanceRows`, `holdRows`, `cryptoRows`); medians, group returns and the outlier band of the Hold quality and momentum chart (`robustSpan`); the first rebalance total (sum of its fills).
- Times: every moment in the viewer's local time (`stamp`, `hhmm`, `relDay`); the zone is named once per screen. Market times keep their own label (Hold rebalance 10:00 New York, AI judge runs ET, the crypto run 00:05 UTC).
- The next rebalance moment and overdue state (`rebalanceWhen`), the crypto run countdown and "Today's run not recorded" (`runLate`: the last run is from an earlier UTC day and the run time plus its retries has passed), the month a monthly result counts from (`monthStart`: the API's `from`, falling back to the closes), crypto earlier runs (activity feed), skip reasons and left-out groups in plain words, idea groups (`groupOf`), the paused-state wording.

**Built-in lookups (not from the API; listed so nobody mistakes them for data):** the sector groups of the market maps (`SECTOR_OF` in `src/data/derive.js`: Chips, Software, Platforms, Health, Industry, Consumer, Energy, Materials, Real estate; it knows all 60 names of the November 2026 ranking, and an unknown name falls into "Other"); the NYSE holidays and session times (`src/design/markets.js`, 2026 and early 2027); the benchmark name "halal list"; what a pause stops (read from the engine code: a paused strategy still sells, the whole bot paused also stops Hold's rebalance and sells); the Hold "25 of 25" slots (settings `hold.holdings`). Decorative: the aurora light, grain, glows, pings, orbiting dots, odometer rolls, entrance motion, and the hero horizon (the real series drawn as art).

### Known limits on real data

- The whole-bot pause is labelled "Kept after restart": the bot restores it on restart (`TradingControl` in `mrmrktkt/dashboard/controls.py`).
- Worst drop in the monthly results is measured at daily closes (the Reports month hero says "Drop at closes"), so a dip inside a day on the value charts can be deeper.
- From ten daily closes the charts switch to the daily history, whose first point has no benchmark (one reading compares nothing): the lines are then indexed at the second close.

## Viewing real data locally

Point the dev server at a running bot (this example uses port 9100; the default is 9000):

```bash
VITE_API_TARGET=http://127.0.0.1:9100 npx vite --host 127.0.0.1 --port 4357 --strictPort
# real data:   http://127.0.0.1:4357/#/hold
# sample data: http://127.0.0.1:4357/?fixtures=full#/hold   (?fixtures=empty: just launched; ?fixtures=off: Hold off)
```

A backend that serves `dist/` (the tracked build) shows the same pages on its own origin, for example `http://127.0.0.1:9100/`.

## Browser caveats

- Needs a current Chrome, Edge, Safari 16.4+ or Firefox (registered CSS properties, container queries, backdrop-filter).
- Software WebGL (headless without a GPU) logs "GPU stall due to ReadPixels" warnings; real GPUs do not. If frames drop under 40 in the first 2.6 s the app switches to "still" mode (all animation in final state).
- Dev only: Motion logs a reduced-motion notice when reduced motion is on; the production build does not.
- Do not use Chrome `--virtual-time-budget` for captures (animations do not advance). Capture scripts from the preview are not included.
- 60 fps is by design (pixel ratio capped at 2, loops stop on a hidden tab or when paused); the earlier review measured 60 fps idle and hover on Apple GPU, and about 42 fps for a crosshair sweep under 4x CPU throttle before the hover state was moved out of the page root (not re-measured).

## Running and building

`frontend/` is the source of truth; the external preview is no longer required. Run commands from this directory using the installed dependencies.

```bash
npm run dev              # http://127.0.0.1:5173
npm run build            # dist/index.html and dist/assets/ (tracked for deployment)
npm run preview          # inspect the production build locally
npm test                 # node --test tests/
npm run lint:tokens      # validate page CSS tokens
```

The dev server proxies `/api` to `http://127.0.0.1:9000`. Override it when starting Vite, for example `VITE_API_TARGET=http://127.0.0.1:9100 npm run dev`. Production API requests use the dashboard's own origin. Preview serves static files only; use fixtures there, or serve `dist/` through the backend for real data.

The committed `.env` sets `VITE_USE_FIXTURES=0`, so real API data is the default. Query parameters go before the hash, for example `http://127.0.0.1:5173/?fixtures=full#/hold`:

- `?fixtures=1` or `?fixtures=full`: full deterministic sample, even with the environment set to `0`.
- `?fixtures=empty`: funded account at launch, with no trades.
- `?fixtures=off`: full sample with Hold switched off and two weekly reports.
- `?fixtures=0`: real API. With no fixture parameter, `VITE_USE_FIXTURES=0` selects real data; other environment values retain the full-sample fallback.

Add `&token=example` in sample mode to exercise the control-token prompt. Real writes send a configured token in `X-Control-Token`; GET requests never send it. HashRouter and the approved UI are preserved. The shell polls `GET /api/v2/intraday` with the rest of its data; `useValueSeries` (see DESIGN.md) draws it until the daily history has ten closes. Hunting endpoints are not requested while Hunting is off. Moments are shown in the viewer's local time.

## Final real-data pass (26 Nov)

Day-one fixes on the real records: the hero's first figure shows the starting money instead of repeating Since start; "Against benchmark" waits for the second close ("benchmark from next close") and is measured over the closes; value lines end on the saved close; the Reports month hero follows the API's `from` ("from launch"); a missing crypto run shows "Today's run not recorded"; short daily histories fill the chart and print '25 Nov' ticks; the top scale label is no longer half cut on time-stamped charts; narrow map group labels end in an ellipsis; the off Hunting tile shows its cash as a figure; the whole-bot pause says "Hold waits". One sample change was made on purpose: TJX (a retailer) moved from Industry to a new Consumer group, so the sample maps show a small Consumer group.
