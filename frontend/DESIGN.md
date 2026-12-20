# Tharwa: Aurora Terminal design system

One design for the whole dashboard. Aurora gives the skin (deep night, moving aurora light on hero surfaces, bento tiles, huge numerals, glowing charts). Terminal gives the instruments (market clocks, ticker, command palette, heat map, crosshair chart with a drop-from-peak pane, dense mono data, wire-style activity). Overview leans Aurora; data-heavy pages lean Terminal (use `DataTable`, `HeatMap`, `ProChart`, `Wire`, `dense`).

Plain words only. Say "strategies", never "sleeves". No slogans, no helper paragraphs: labels, pills and numbers explain the screen. API field names keep their original names (`sleeves`, `thesis`); the UI says "strategy" and "idea".

## Run

```bash
npm install
npm run dev -- --port 4321     # dev server (script default is already 127.0.0.1:4321, strictPort)
node scripts/lint-tokens.mjs   # page CSS may not contain hex/rgb literals, px font sizes or !important
npm run build                  # -> dist/index.html, ONE self-contained file (opens from disk)
npm run preview                # serves dist on 127.0.0.1:4321
```

Capture screenshots (needs the dev or preview server running; uses installed Chrome through puppeteer-core):

```bash
URL=http://127.0.0.1:4321/ node scripts/capture.mjs shots hero full phone laptop paused palette reduced chart
#   width:820      Overview at any width; prints whether page navigation is visible (must always be true)
#   empty          every route with ?fixtures=empty: the shell must survive and no console errors may appear
#   poll           waits past a 30 s poll: the chart must keep its canvas, range and hidden lines
#   route:/hold   captures any route (hash), e.g. node scripts/capture.mjs out route:/hold
GPU=metal ...                  # real GPU instead of software GL
node scripts/motion.mjs frames # DevTools screencast -> 12 fps jpgs; then:
/opt/homebrew/bin/ffmpeg -framerate 12 -i frames/frame_%03d.jpg -c:v libx264 -pix_fmt yuv420p out.mp4
```

Do not use Chrome `--virtual-time-budget` (it does not advance animations). The app also has "still mode": if the browser renders under 40 frames in the first 2.6 s it shows every animation in its final state (`<html data-still>`).

## Working agreement (parallel page work)

All six pages are built and integrated; the rules below stay the way to add or change a page. Shared changes now go through whoever owns the foundation (see "Integration changes" at the end for what the shared kit gained).

- A page designer edits ONLY `src/pages/<Name>/` (Hold, Hunting, Crypto, Reports, System). You may add page-specific components, CSS and helpers inside that folder.
- Never edit shared files: `src/design/*`, `src/components/*`, `src/data/*`, `src/state/*`, `src/hooks/*`, `src/App.jsx`, `src/api.js`, `src/fixtures/*`, `src/utils/*`, this file. Shared changes are REQUESTED (write down what and why), not made.
- Routes already exist: `/` Overview, `/hold`, `/hunt`, `/hunt/:id` (same component, read `useParams().id`), `/crypto`, `/reports`, `/system`. Each page's default export is rendered inside `AppShell`, loaded lazily (`React.lazy` + `Suspense` in `App.jsx`), so a broken page file never takes the others down.
- Your page component starts with `<PageHeader/>` then a `<div className="bento">` of `Tile`s.
- Page-local CSS: prefix every class with your page name (`.hold-...`; Overview is the reference and uses `.ov-...`), import it in your page file, use only tokens (`var(--...)`). `node scripts/lint-tokens.mjs` enforces it. Never use `!important`: ProChart and HeatMap take a responsive `height` prop instead.
- Before you hand over: open `#/kit` (every shared component in every state), load your page with `?fixtures=empty` (must show empty states, never a blank screen), run `capture.mjs ... empty poll`, and test 390, 820, 1024 and 1440 wide.
- Your page is wrapped in an error boundary, and so is every Tile body, so one bad value shows an error tile instead of removing the shell. Still guard your own maths: use `minus`, `percentOf`, `finiteNumber` so a null never turns into 0 or Infinity.
- Overlays (drawer, dialog, toast) are portalled to `document.body`; a Tile never keeps a `filter` or `transform` after its entrance, and pause drains colour with a fixed backdrop layer, so `position: fixed` inside a page is safe. Do not add `filter`/`transform` to a Tile or page wrapper yourself.
- Do not call `useNow()` in a page root (it re-renders the whole page every second). Call it in a small leaf component (see `HoldFoot`, `LiveRun`).
- Single-key shortcuts (1-6, /) ignore focus inside buttons, radios, tabs and anything marked `data-local-keys`; mark your own keyboard-driven widgets with it.
- Dev only: with reduced motion emulated, Motion prints "You have Reduced Motion enabled" in the console. It does not appear in the production build; ignore it.

## Data-access rule

Read data ONLY through the copied API layer: `src/api.js` (one function per endpoint, fixtures mode ON by default here; `?fixtures=empty` for the empty state, `?fixtures=0` for a real server). Shapes are exactly those in `mrmrktkt-dev/docs/dashboard-v2-api.md`. Never import `fixtures/*.json` or `sample-data.json` directly and never reshape the JSON by hand: derive in pure functions: shared ones live in `src/data/derive.js` (`performanceRows`, `rowsKey`, `minus`, `percentOf`, `sectorOf`, `picksOf`, `picksFor` (all scenarios), `rebalanceAt` (14:30 UTC on the date), `reasonOf` and `REASONS` (why a big move was not held: one label and tone for every page), `toWireItems`, `plainWords`, `judgeState`, `ago`) and `src/data/strategies.js` (`strategyRows`, `strategyRow`, `strategyState` 'off'|'paused'|'active', `pausedLabel`, `reasonWords`, `confirmCopy`, `SETTINGS_KEY`), page-specific ones next to your page. Request additions to the shared file rather than copying.

- Shell data already polled for you (do not refetch): `const { overview, hold, crypto, settings, system, theses, intraday } = useShellData()` (each is `{ data, error, loading, refresh }`), plus `hunting` ('on' | 'off' | null while unknown).
- Your own data: `usePolling('key', () => api.getActivity(100))` (30 s polling, pauses when the tab is hidden; `{ enabled: false }` sends nothing).
- Hunting endpoints (`getJudgeRuns`, `getMissedOpportunities`, `getThesis`) are read ONLY through `useHuntPolling(key, loader)` (`state/ShellData.jsx`); ideas come from the shell's `theses`. While Hunting is off nothing is requested and the result is `{ data: null, error: HUNT_OFF, loading: false }` with `error.status === 503`, exactly what the server would answer, so "503 means Hunting is off" still holds. Never call a hunting endpoint with plain `usePolling`: the browser console would show 503s.
- Value over time (hero lines, ProChart, AreaChart): `const series = useValueSeries(key, dailyPoll)` (`state/ShellData.jsx`; key 'total' with `usePolling('history', api.getHistory)`, or 'hold' / 'hunt' / 'crypto' with that strategy's `getSleeveHistory` poll). It returns `{ mode: 'daily' | 'intraday' | 'none' | 'loading', points, resolution }`: the daily history once it has `DAILY_MIN` (10) recorded days, before that the intraday series (`GET /api/v2/intraday`: launch point with the starting money, then every market bar). `points` always have the daily shape of the key (`{ date, total, sleeves, benchmark_value }` or `{ date, value, benchmark_index, btc_index }`); intraday points add `time` (UTC seconds) and `at`, and have no benchmark or Bitcoin index (null: draw no benchmark line, never invent one). Feed them to your row builder (`performanceRows` handles both and leaves out a series that never has a value) and pass the rows to ProChart/AreaChart as they are. 'loading' -> Skeleton, 'none' -> your empty state. The intraday line's last bar takes the saved close of its New York day (stock keys only), so the line ends on the headline figure. Pure versions: `valueSeries`, `intradayPoints`, `seriesId`, `dayMove` in `data/series.js`.
- Since start and today: dollars since start are `gainSinceStart(value, return_pct)` (`data/derive.js`), never "value minus the first daily close" (on day one that close IS today's value and reads $0). The latest day's move is `dayMove({ key, daily, intraday, launchAt: overview.total.started_at })`: close against close, or on day one the first close against the starting money (`since: 'launch'`); `dayChange` ignores time-stamped points. A hero's first figure is `dayFigure({ move, asOf, zone, start: startValue(value, return), startedAt })` (one rule for every hero): 'Today' / 'Last day · 26 Nov' with the move, and on day one 'Starting money' with the money the strategy started with (the launch day's move would repeat Since start). A comparison (benchmark, coin basket, Bitcoin) is known from its second reading (`readings`, `comparisonKnown`): with one reading show '–' and 'from next close' (stocks) or 'from next run' (crypto), never a 0.00 made by construction.
- Pause state: `const ui = useUI(); ui.paused, ui.setPaused(bool), ui.say('toast text')`. One flow for the whole bot and for each strategy: `ui.askControl('pause'|'resume', 'all'|'hold'|'hunt'|'crypto')` opens the shell's confirm step, the write runs through `ui.control(action, target)` (never throws, resolves `{ ok, message }`), `ui.pending[target]` and `ui.results[target]` carry the state and the latest outcome. A 401 opens the shell's token prompt (see Control token). Pages never write their own pause code: put `<StrategyControl strategy="hold" />` in the `PageHeader` actions.
- Palette commands for your page: `usePaletteCommands('Hold', useMemo(() => [{ id, label, keywords, run }], []))`. The shell's palette already has: every page, pause or resume the bot and each strategy (asks first), forget the control token, every Hold stock, every Hunting idea (opens `#/hunt/:id`) and every Crypto coin. For stocks and coins it navigates and then calls `emitJump(kind, id)` (`hooks/jump.js`); the owning page listens with `useJump('stock' | 'coin', handler)` and `whenElement(id, cb)` waits for the element. Pages register only their own jumps, filters and chart ranges.
- Clock: `useNow()` in leaf components only (fixtures: starts at the snapshot time so session states match the data).
- Health and the AI judge: the top bar shows "All systems OK", the failing checks, or "Not checked yet" when every check is null (just launched; unknown is never a failure) (from `system.health`); `judgeState(runs)` and `judgeFailureItem(runs)` turn `/api/judge-runs` into a pill and a feed row. Overview shows both.
- Loading: render `Skeleton`s. Failure: `EmptyState tone="error"` with a retry action.

## Tokens (`src/design/tokens.css`; JS reads them via `src/design/tokens.js`)

| Group | Tokens |
|---|---|
| Surfaces | `--bg #07060e`, `--surface #0e0c18`, `--surface-2 #151228`, `--surface-3 #1d1936`, `--tile-fill`, `--line/-2/-3` |
| Ink | `--ink #f4f2ff`, `--ink-2 #b9b5cf`, `--ink-3 #9a96b4` (floor for small text, 5.4:1 or better on every surface) |
| Strategies | Hold `--hold #5b7cff` / `--hold-ink #a3b5ff`; Hunting `--hunt #e35bff` / `--hunt-ink #f2a8ff`; Crypto `--crypto #ff8a3d` / `--crypto-ink #ffb98a`; each has `--*-rgb` |
| Meaning | `--up #3df2a6`, `--down #ff6b85`, `--warn #ffd25c` (paused, paper), `--bench #9a96b4` (always dashed), `--accent #c9d3ff` (focus, crosshair, portfolio line) |
| Heat map | `--heat-neg/-mid/-pos` rgb triplets: the HeatMap cells and `HeatLegend` both read them |
| Glass and chrome | `--glass-1/2/3`, `--scrim`, `--grad-active`, `--bg-rgb`, `--surface-rgb`, `--white-rgb`, `--black-rgb`, chart colours `--grid-line --crosshair --chart-sep --chart-ref` |
| Type | `--font-display` Bricolage Grotesque (numerals, headings), `--font-text` Geist, `--font-mono` Geist Mono (all data). Scale: `--fs-hero` (clamp 60-152), `--fs-xl` 40-56, `--fs-lg` 30, `--fs-md` 22, `--fs-base` 14, `--fs-sm` 13, `--fs-xs` 12, `--fs-label` 11 (the floor; nothing smaller), `--fs-title` 24, `--fs-subtitle` 17, `--fs-stat` 32/26, `--fs-num-md` 20, `--fs-num-sm` 16 |
| Space | 4 px grid `--s-1` .. `--s-16`; `--gap` 16 (12 at <= 768); `--page-pad` 28 (14 phone); `--page-max` 1640 |
| Radius | `--r-xs 6`, `--r-sm 10`, `--r-md 14`, `--r-lg 24` (tiles), `--r-pill` |
| Elevation | `--e-tile`, `--e-pop`, `--e-glow` |
| Motion | `--dur-instant 90`, `--dur-fast 160`, `--dur-med 320`, `--dur-slow 700`, `--dur-draw 1600` ms; `--ease-out` (arrivals), `--ease-inout` (draws), `--ease-snap` (lifts); `--stagger 70ms` |

Type rules: tabular figures everywhere (`.mono` for data; `BigNumber`, `.display`, `.display-tight` and `.pill` all set `tnum`). Never Inter, Roboto or Arial. Colour text with `-ink` variants; the base strategy colours are for fills, strokes and glows.

## Colour identity per strategy

Hold = cobalt, Hunting = fuchsia, Crypto = orange. The same strategy has the same colour on every page: in its tile glow, badge, ring segment, chart line, sparkline, activity tag, table accents. Set it on any element with `style={STRATEGY_VARS[key]}` (from `design/tokens.js`) which defines `--s`, `--s-ink`, `--s-rgb`, then use `var(--s)`. Up/down colours are only for direction, never for identity. Paused/paper use `--warn` yellow.

## Layout grid and breakpoints

12-column bento (`.bento`, `gap: var(--gap)`). THE breakpoint set (also in `tokens.css`): phone <= 640, tablet 641-1023 (bottom dock), laptop >= 1024 (top navigation), wide >= 1280 (12 columns, full labels), desktop >= 1440. Pair a max-width with a min-width one pixel higher (max 767 / min 768). Spans: `<Tile span={{ base: 12, md: 6, lg: 6, xl: 4 }}>` (base = single column, md >= 768, lg >= 1024, xl >= 1280). Tile area signals weight (on Overview Hold is the widest strategy tile). Must work from 390 px with no horizontal scroll. Below 1024 the bottom dock is the navigation, from 1024 the top bar is; do not add your own. Clocks and ticker scroll away; only the top bar and pause banner are sticky (`--shell-h` is kept equal to its height and drives `scroll-padding`).

## Motion rules

- Load choreography: tiles rise out of a blur in `order` sequence (`Tile order={n}`, 70 ms apart); tiles below the fold enter when scrolled into view. Charts and sparklines start drawing when visible: pass `play` from `useInViewOnce()`.
- Numbers tick: `BigNumber` rolls like an odometer and re-rolls when its text changes.
- Charts draw in (1.2 to 1.7 s, `--ease-inout`). Hover and press: tiles lift 3 px and light under the pointer; buttons scale to 0.95.
- Aurora light is for HERO SURFACES ONLY (`AuroraSurface`); everything else is solid glass so text contrast never depends on moving light.
- `prefers-reduced-motion` and still mode: use `useStill()`; when true render final states (`initial={still ? false : ...}`). CSS loops already stop under the media query.
- Performance: canvas pixel ratio capped at 2 (shader also capped at 2.2 MP), tab hidden stops CSS loops (`<html data-hidden>`) and the clocks, paused bot stops all CSS loops (`<html data-paused>`) and drains colour. Animate only `transform`, `opacity`, `filter` and SVG path length.
- Paused state: `ui.paused` freezes loops, desaturates the page, draws an amber frame and a banner. You get this for free; do not build your own.

## Contrast

All text AA on every state. Tile surfaces are solid enough that ink 17:1, ink-2 9.7:1, ink-3 5.4:1 (worst surface `#25203f`); strategy `-ink` tints 7.8:1 or better; mint 10:1, rose 5.7:1. Over the aurora hero the shader stops are dark enough that white is 4.5:1 or better on the brightest stop, and a left/bottom scrim sits under text. Heat map cells keep white text 4.5:1 at both scale ends. Put small text on tiles, never directly on the aurora.

## Shared components (`import { ... } from '../../components'`)

| Component | Props | Use |
|---|---|---|
| `AppShell` | none (routes render in `<Outlet/>`) | Frame: top bar, nav, search, bot status, pause, clocks, ticker, banner, dock, palette, confirm, toast. Pages never render it. |
| `Tile`, `TileHeader` | Tile: `strategy`, `spot`, `span {base,md,lg,xl}`, `order`, `eager`, `beam`, `tilt`, `flush`, `calm` (no hover lift or pointer light: use on tables and maps), `label`. Header: `title`, `kicker`, `aside`, `level` | `<Tile strategy="hold" span={{base:12,xl:6}} order={2}><TileHeader kicker="Hold" title="Positions" aside={<Pill/>}/>...</Tile>`. `eager` plays the entrance at load; default plays when scrolled in. |
| `AuroraSurface` | `paused`, `scrim` ('left'/'none'), `strategy` ('hold'/'hunt'/'crypto': one-colour light; omit for the Overview multicolour set) | First child of a `flush` hero Tile. Hero only. Crypto uses `strategy="crypto"`; Hold and Hunting keep their own CSS lights (`.hold-light`, `.hunt-light`), which are lighter on the GPU. |
| `BigNumber` | `text` (formatted), `size` hero/xl/lg/md/sm, `delay`, `rounds`, `stagger`, `duration`, `currency` 'raised', `tone`, `glow` | `<BigNumber text={money(v)} size="xl" />` odometer numerals. |
| `Delta` | `value`, `kind` pct/pts/money/num, `digits`, `arrow`, `invert`, `size` | `<Delta value={pnl_pct} kind="pct" digits={1} arrow />` signed and tinted, mono. |
| `Pill`, `StatePill`, `StrategyBadge`, `Kbd` | Pill: `tone` neutral/up/down/warn/hold/hunt/crypto, `dot`, `live`. StatePill: `state`, `label`, `paused`. StrategyBadge: `strategy`, `size`, `dotOnly` | Tags, states (`state={s.state} paused={ui.paused}`), strategy name with glowing dot. |
| `Button`, `Icon` | `variant` ghost/solid/warn/up/danger, `size`, `icon` | Icons: pause, play, refresh, key, search, overview, hold, hunt, crypto, reports, system. |
| `Seg` | `value`, `options [{value,label,hint}]`, `onChange`, `label`, `size` | Segmented control (range, view switches). |
| `Ring` | `segments [{key,value,share,cash}]`, `centre {value,label}`, `size`, `active`, `onActive` | Allocation donut, linked hover. |
| `Sparkline` | `data` (null = gap), `color`, `height`, `baseline`, `delay`, `play` | Width fills parent. |
| `AreaChart` | `data [{date,...}]` or time-stamped `[{time,at,date,...}]`, `series [{key,label,color,fill,dashed}]`, `height`, `format`, `play` | Compact SVG chart with hover readout; time-stamped points read '25 Nov · 18:05' (local) in the end labels and readout; axis ticks get decimals on narrow ranges. |
| `ProChart` | `rows [{date,<key>}]` (null = gap, the line breaks) or time-stamped `[{time (UTC seconds),at,date,<key>}]` from `useValueSeries` (time axis and crosshair label in local time: '18:05', '26 Nov', '25 Nov · 20:40'; same glow, gradient and draw-in; a closed market takes no room; the chart is rebuilt once if the kind changes; fewer than two rows shows "No history yet"), `series [{key,label,color(hex),kind 'area'/'line',dashed}]`, `lower {key,label,style}`, `range`, `ranges [{value,days}]`, `hidden`, `focus`, `baseline`, `play`, `onHover` (keep it a stable setState), `height` (number or `{base,md}`), `format(n)`, `label`, `markers [{time,kind 'buy'/'sell',text}]` (on a time-stamped chart a date marks that date's first point; `time` in seconds or `at` snaps to the first point at or after it); a series may set `lineStyle: 'dotted'` so two reference lines differ by pattern as well as colour | Pro chart (Lightweight Charts v5): crosshair, glow and end dots on every line, lower pane, draw-in once. Created once; polls update in place and keep range/hidden/focus. Memoise `rows` (use `rowsKey`). Resolve colours with `tok('--hold')`. Fewer than 30 rows spread across the whole pane (room at both ends for the axis labels) and a dated short series prints '25 Nov' ticks; the right room otherwise is four bars on long series and a share of the length on short ones (time-stamped charts keep ~26 px so the last label is never cut); time-stamped and short charts hide a top or bottom scale label that would be cut. |
| `DataTable` | `columns [{key,label,align,sortable,mono,width,render,sortValue,hideBelow (viewport px),wrap}]`, `rows`, `rowKey`, `defaultSort`, `onRowClick` (Enter/Space), `dense`, `empty`, `loading`, `maxHeight`, `selectedKey`, `stickyFirst`, `footer`, `caption` | Sortable (aria-sort), sticky header, mono right-aligned figures, skeleton rows while loading. |
| `HeatMap`, `HeatLegend` | `items [{id,label,group,weight,change,sub}]` (items without a finite weight or change are left out: count them yourself), `groups`, `domain`, `renderTip` (tap opens a sheet on phones), `spotlightId`, `formatChange`, `onSelect` (cells become buttons; without it they are not tab stops), `height` (number or `{base,md}`), `play` | Treemap; cell id is `cell-<id>`. The palette's "jump to stock" scrolls to `cell-<SYMBOL>`: a Hold page must render a HeatMap, or give its rows/cards that same id. A narrow group's name ends in an ellipsis (its share and change are dropped first); short cells use less padding. Groups come from `sectorOf` / `SECTOR_ORDER` (`data/derive.js`). |
| `Wire` | `items [{id,at(Date),strategy,kind,text,detail,tone}]`, `now`, `limit`, `play` | Activity as a wire feed with a "45m ago" column. Text is passed through `plainWords`; build items with `toWireItems(api activity)`. |
| `Ticker`, `ClockStrip` | none | Already in the shell. |
| `CommandPalette` | none | In the shell; extend with `usePaletteCommands`. |
| `ConfirmDialog` | `open`, `title`, `line` (one sentence), `glyph` (round pause/play mark tinted by `tone`), `pills`, `confirmLabel`, `cancelLabel`, `tone`, `onConfirm`, `onCancel`, `initialFocus` | Portalled, focus-trapped modal; Esc cancels; focus starts on the safe (cancel) button. Pills replace paragraphs. |
| `TokenDialog` | `ask {action,target,wrong,busy}`, `actionLabel`, `onSubmit`, `onCancel` | The control-token prompt. The shell renders it; pages never do. |
| `StrategyControl` | `strategy`, `size` | The one Pause/Resume button for a strategy (header actions). Asks first, same words everywhere, hidden while the strategy is switched off. |
| `EmptyState` | `title`, `detail`, `tone` quiet/error, `action {label,onClick}`, `compact` | Empty or failed. |
| `Skeleton` | `width`, `height`, `radius` | Loading. |
| `PageHeader` | `title`, `meta`, `actions`, `strategy` | Top of every non-Overview page. |
| `Drawer` | `open`, `onClose`, `title`, `kicker`, `width`, `footer`, children | Detail side panel (bottom sheet on phones), portalled, Esc, focus trap, restores focus. For `#/hunt/:id`. |
| `Tabs`, `TabPanel` | Tabs: `value`, `onChange`, `tabs [{value,label,count}]`, `label`, `idBase`. Panel: `idBase`, `value`, `current` | Real tablist: one tab stop, arrow keys, Home/End. |
| `Stat`, `StatRow`, `KeyValue` | Stat: `label`, `value`, `sub`, `tone`, `size`, `hint`. StatRow: `items`. KeyValue: `items [{label,value,tone}]`, `columns` | KPI figures and label/value lists (static tabular digits; use BigNumber for hero figures). |
| `BarList`, `RankBar` | BarList: `rows [{key,label,value,display,strategy,tone,badge}]`, `max`, `play`. RankBar: `value`, `max`, `strategy`, `tone` | Ranked bars (Hold ranking: weight, return on equity, momentum). |
| `Meter` | `value`, `max`, `limit`, `warnAt`, `label`, `display`, `variant 'bar'/'arc'`, `size`, `strategy` | Gauge: drop from peak against the pause limit (bar), VIX (arc). role=meter. |
| `BarChart` | `data [{label,value}]`, `height`, `format`, `play`, `colorBy`, `showValues` (print every value, not only the hovered one) | Monthly results; signed colours; hover/focus readout; empty state built in. |
| `StatusGrid` | `items [{key,label,ok (true/false/null),detail}]`, `columns` | Health checks with a dot and the words OK / Problem / Unknown. |
| `Timeline` | `items [{id,at,title,detail,tone (wins over strategy),strategy}]`, `now`, `play` | An idea's events, newest first. |
| `Chip` | `strategy`, children | Symbol tag. |
| `Tooltip` | `content`, `side` | Hover and focus explanation (Esc hides). |
| `TableToolbar` | `filter`, `onFilter`, `placeholder`, `count`, `total`, children | Filter box, count and your own controls above a table. |
| `ErrorBoundary` | `compact`, `resetKey` | Already wrapped around every route and every Tile body. |

Formatters (`src/utils/figures.js`): `money`, `signedMoney`, `num`, `pct` (value already in % units), `pts`, `price`, `qty`, `shares` (fractional shares without padding zeros), `tone`, `dayMonth` (a calendar date 'YYYY-MM-DD' -> '25 Nov'), `countdown`, `phaseLabel` (the bot's `market_phase` -> 'Pre-market' / 'Market open' / 'After hours' / 'Market closed'; 'overnight' covers nights, weekends and holidays), true minus sign, `–` for null. `utils/format.js` is the API layer's own and stays as copied.

Time rule (one formatter for every moment, `src/utils/figures.js`). A moment (as-of, when something happened, up since, paused since, a report's time) is shown in the viewer's local time: `stamp(d)` '26 Nov · 06:07', `hhmm(d)` '06:07' (`hhmm(d, undefined, true)` adds seconds), `localDay(d)` '26 Nov', `relDay(d, now)` 'Today 06:07' / 'Yesterday 23:10' / '20 Nov' (local days), `pointLabel(row)` for a chart row (time-stamped '25 Nov · 18:05', dated '25 Nov'). Each takes a Date, an ISO or naive UTC timestamp. A screen names the zone ONCE, on its hero as-of line: `stamp(asOf, { zone: true })` '26 Nov · 06:07 Riyadh' (`zoneLabel()` gives the city of the viewer's zone); feeds, tables, pills and tooltips show bare local times. Times that belong to a market keep that market's own label and are not converted: the Hold rebalance '10:00 New York', AI judge runs 'ET', the crypto daily run '00:05 UTC'. Never print 'UTC' after a converted moment, and never use `toISOString()` or `getUTC*` to display a moment.

## Control token

When a write (pause or resume) answers 401, the shell opens the token prompt, keeps the token for this browser session only (`sessionStorage`, memory when that is blocked) and retries. `api.js` exports `getControlToken()` and `setControlToken(t)` (null clears) and sends `X-Control-Token` on POST calls only. A wrong token asks again ("Wrong token"); cancelling shows "No token given" as the result. Fixtures mode keeps working: add `?token=<value>` and the sample writes answer 401 until that token is sent, so the dialog can be seen without a server.

## Wording and numbers on every page

- Strategy pause wording comes from `data/strategies.js`: "Paused by you", "Paused · drop limit", "Paused · behind benchmark"; the confirm step text is `confirmCopy`. Every pause, the whole bot's included, is "Kept after restart" (the backend keeps it). The whole bot paused also stops Hold's rebalance and sells, so its pills are "No buys", "Hold waits", "Kept after restart".
- The market phase is always `phaseLabel(...)`, never the raw value; the top bar says "Connecting" only until the bot has answered.
- Why a big move was not held: "Held", "Idea waiting" (fuchsia), "Rejected" (rose), "Seen, not chosen", "Not seen" (`reasonOf`), the same on Hunting and Reports.
- Hero returns and points use two decimals on the strategy pages (`+6.70%`, `+1.90 pts`); compact tiles (Overview strategy tiles, tables) use one. Levels (weights, shares, cash) never carry a plus sign; unknown is an en dash.
- A strategy's value, return and drop from peak come from the same `overview.sleeves` entry on every page, so Overview and the strategy page always agree.

## The kit (`#/kit`)

A hidden route (not in the navigation) that renders every shared component in its data, loading, empty and error states. It is the visual reference and a regression check. `#/kit` with `?fixtures=empty` must also render.

## Known limits and decisions

- 13 Oct has no total, crypto or benchmark value in the sample data. Every chart shows it as a gap (the line breaks; the hero horizon breaks too). The decorative hero is not smoothed over it.
- Pause desaturation is a fixed backdrop layer (`.freeze-drain`), not a filter on the page.
- Idle CSS loops that animate registered custom properties (logo orb, hero beam, ring orbit) cost a layout pass per frame; measured fine on a laptop GPU, but not rewritten to transform-only. Do not add more of them.
- Overview's strategy values sit above the fold at 1440x900 (tiles start at about y 663); at 1024 the single-column layout puts them below it.

## Integration changes (after the five page builds)

Shared: `api.js` control token; shell-level control flow in `state/ShellData.jsx` (`askControl`, `control`, `pending`, `results`, token prompt, shared `theses` poll); `StrategyControl`, `TokenDialog`, `ConfirmDialog` `line` and `glyph`; `AuroraSurface strategy`; `ProChart` per-series `lineStyle`; `BarChart showValues`; `Seg` keeps a tab stop when no option is chosen; `Icon.refresh` and `Icon.key`; `DataTable` sticky first cell takes the row tint; `HeatMap` ignores items without weight or change; `Timeline` tone wins over strategy; `BigNumber` hidden probe no longer widens the page; `usePolling` exports `INTERVAL_MS`; `AppShell` scrolls to the top only when the page changes (not on `#/hunt` to `#/hunt/:id`) and no longer counts unknown health checks as failures; `hooks/jump.js`; `data/strategies.js`; shared `rebalanceAt`, `picksFor`, `reasonOf`; `shares`. Declined (reasons in the integration report): a shared GroupedBarChart (single user), StatusGrid container queries, Seg scroll mode, judge-run and event helpers, and the Wire amber text rule (it is part of the approved Overview).

## Real-data pass (shared foundation, 26 Nov)

Day-one real data (one daily close, Hunting off) exposed: the raw market phase ('overnight') and "Connecting" in the top bar (`phaseLabel`); 503s in the console from hunting reads while Hunting was off (`useHuntPolling`, gated shell `theses`); "Clears on restart" (the whole-bot pause now survives a restart); every moment printed in UTC (local-time rule above; the shared Wire, Timeline and pause banner follow it); "$0" since start on the Overview, Crypto and Hunting heroes (they subtracted the first daily close; `gainSinceStart`); no value line before ten daily closes (`intraday` in the shell, `useValueSeries`, time-stamped rows in ProChart and AreaChart; `performanceRows` no longer blanks every line when one series, such as an off strategy or the intraday benchmark, never has a value). `#/kit` has a "Value since launch" section (the total through `useValueSeries`, plus the intraday kind on ProChart, AreaChart and Sparkline) to check both kinds on real and sample data.

## Porting into mrmrktkt-dev/frontend

The data layer files (`api.js`, `fixtures/`, `hooks/usePolling.js`, `utils/format.js`, `utils/charts.js`) are copied unchanged except `api.js`'s `detectFixtureMode` (fixtures default ON here), the control-token support in `api.js` (mirror it in the real frontend's client), `usePolling`'s exported `INTERVAL_MS`, and the fixture responder's token check. This project uses React 19, `react-router-dom` HashRouter, plain CSS (no Tailwind), `lightweight-charts` 5 (panes need v5; the real frontend is on 4.2), `motion`, `cmdk`, `d3-*`.
