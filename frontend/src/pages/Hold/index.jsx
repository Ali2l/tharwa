import { useCallback, useMemo, useRef, useState } from 'react'
import { api } from '../../api.js'
import usePolling from '../../hooks/usePolling.js'
import { useShellData, useUI, usePaletteCommands, useValueSeries } from '../../state/ShellData.jsx'
import { dayMove } from '../../data/series.js'
import { useStill } from '../../hooks/ui.jsx'
import { PageHeader, Tile, Skeleton, EmptyState, StatePill, Pill, StrategyControl, LiveMovers } from '../../components'
import { useJump, whenElement } from '../../hooks/jump.js'
import { finiteNumber } from '../../utils/format.js'
import { NextRebalance, Summary } from './Summary.jsx'
import { HoldMap } from './HoldMap.jsx'
import { HoldChart, RANGES } from './HoldChart.jsx'
import { LastRebalance } from './LastRebalance.jsx'
import { Positions } from './Positions.jsx'
import { WhyPair } from './Why.jsx'
import { WhyDrawer } from './WhyDrawer.jsx'
import { HowPicks } from './HowPicks.jsx'
import { botPausedLabel, pausedLabel, shareLabel } from '../../data/strategies.js'
import { holdRows, holdRowsKey, rulesOf } from './derive.js'
import './hold.css'

/** Hold: what the long-term strategy owns, why those stocks, and when it next changes. */
export default function Hold() {
  const { overview, hold, settings, intraday } = useShellData()
  const ui = useUI()
  const still = useStill()
  const history = usePolling('hold-history', () => api.getSleeveHistory('hold'))
  const activity = usePolling('hold-activity', () => api.getActivity(100))
  // the stock picked on the map or in the table (map spotlight + selected row); `pick` counts picks from the map so the table can scroll to them
  const [selected, setSelected] = useState(null)
  const [pick, setPick] = useState(0)
  const [view, setView] = useState('all')
  // chart state (the hovered day is kept inside HoldChart)
  const [range, setRange] = useState('3M')
  const [lower, setLower] = useState('drawdown')
  const [hidden, setHidden] = useState({})
  const toggle = useCallback((k) => setHidden((h) => ({ ...h, [k]: !h[k] })), [])
  const chartUi = useMemo(() => ({ range, setRange, lower, setLower, hidden, toggle }), [range, lower, hidden, toggle])

  // value over time from day one: the daily history once it has ten closes, the since-launch intraday series before that
  const series = useValueSeries('hold', history)
  const startedAt = overview.data?.total?.started_at
  const day = useMemo(() => dayMove({ key: 'hold', daily: history.data?.points, intraday: intraday.data, launchAt: startedAt }), [history.data, intraday.data, startedAt])

  // identical polls give the identical rows array, so the chart is not touched
  const cache = useRef({ key: null, rows: null })
  const rows = useMemo(() => {
    if (series.mode === 'loading') return null
    const r = holdRows(series.points)
    const k = holdRowsKey(r)
    if (cache.current.key !== k) cache.current = { key: k, rows: r }
    return cache.current.rows
  }, [series])

  const sleeve = overview.data?.sleeves?.find((s) => s.name === 'hold') ?? null
  const holdCfg = settings.data?.hold
  const rules = useMemo(() => rulesOf(holdCfg), [holdCfg])
  const off = sleeve?.enabled === false || holdCfg?.enabled === false
  const sleevePaused = sleeve?.state === 'paused'
  const onMapPick = useCallback((sym) => { setSelected(sym); setPick((n) => n + 1) }, [])

  // the palette's "jump to stock": select it (map spotlight and table row) and bring its map cell into view
  useJump('stock', useCallback((sym) => {
    setSelected(sym)
    whenElement(`cell-${sym}`, (el) => el.scrollIntoView({ behavior: still ? 'auto' : 'smooth', block: 'center' }))
  }, [still]))

  const go = useCallback((id) => () => document.getElementById(id)?.scrollIntoView({ behavior: still ? 'auto' : 'smooth', block: 'start' }), [still])
  const commands = useMemo(() => [
    { id: 'hold-go-map', label: 'Hold: market map', keywords: 'jump stocks treemap', run: go('hold-map') },
    { id: 'hold-go-perf', label: 'Hold: against the halal list chart', keywords: 'jump performance', run: go('hold-performance') },
    { id: 'hold-go-rb', label: 'Hold: last rebalance', keywords: 'jump bought sold', run: go('hold-rebalance') },
    { id: 'hold-go-pos', label: 'Hold: positions table', keywords: 'jump stocks', run: go('hold-positions') },
    { id: 'hold-go-why', label: 'Hold: why these stocks', keywords: 'jump quality momentum return on equity roe', run: go('hold-why') },
    { id: 'hold-go-rank', label: 'Hold: ranking of all candidates', keywords: 'jump rank', run: go('hold-ranking') },
    { id: 'hold-losing', label: 'Hold: show losing stocks', keywords: 'filter positions', run: () => { setView('down'); go('hold-positions')() } },
    { id: 'hold-leaving', label: 'Hold: show stocks that will be sold', keywords: 'filter positions leaving sold', run: () => { setView('leaving'); go('hold-positions')() } },
    { id: 'hold-flagged', label: 'Hold: show flagged stocks', keywords: 'filter missing quality', run: () => { setView('flag'); go('hold-positions')() } },
    ...RANGES.map((r) => ({ id: `hold-r${r.value}`, label: `Hold chart: show ${r.value === '1W' ? 'one week' : r.value === '1M' ? 'one month' : 'three months'}`, keywords: 'range', run: () => setRange(r.value) })),
    { id: 'hold-l1', label: 'Hold chart: lower pane shows drop from peak', keywords: 'drawdown', run: () => setLower('drawdown') },
    { id: 'hold-l2', label: 'Hold chart: lower pane shows ahead or behind the halal list', keywords: 'spread', run: () => setLower('spread') },
  ], [go])
  usePaletteCommands('Hold', commands)

  const count = hold.data?.positions?.length ?? sleeve?.positions_count
  const header = (
    <PageHeader title="Hold" strategy="hold"
      meta={<>
        {sleevePaused && !off ? <StatePill state="paused" label={pausedLabel(sleeve?.state_reason)} /> : <StatePill state={off ? 'off' : sleeve?.state ?? 'waiting'} paused={ui.paused} label={ui.paused && !off ? botPausedLabel : undefined} />}
        <Pill tone="hold">Halal</Pill>
        {count != null && <Pill tone="hold">{count} stocks</Pill>}
        <Pill tone="hold">Monthly</Pill>
        {shareLabel(sleeve?.share_pct) && <Pill tone="neutral">{shareLabel(sleeve.share_pct)}</Pill>}
      </>}
      actions={<StrategyControl strategy="hold" />} />
  )

  if (overview.error && !overview.data) {
    return <>{header}<Tile eager><EmptyState tone="error" title="Cannot reach the bot" detail={overview.error.message} action={{ label: 'Try again', onClick: overview.refresh }} /></Tile></>
  }
  if (!overview.data) {
    return (
      <>{header}
        <div className="bento">
          <Tile eager span={{ base: 12, xl: 4 }}><Skeleton height={560} radius={18} /></Tile>
          <Tile eager span={{ base: 12, xl: 8 }}><Skeleton height={560} radius={18} /></Tile>
        </div>
      </>
    )
  }
  return (
    <>
      {header}
      <div className="bento hold-page">
        <Summary sleeve={sleeve} asOf={overview.data.as_of} startedAt={startedAt} line={series} daily={history.data?.points} day={day}
          dropLimit={rules.dropLimit} paused={ui.paused} off={off} />
        <NextRebalance date={hold.data?.next_rebalance_date} last={hold.data?.last_rebalance?.date} status={off ? 'off' : sleevePaused || ui.paused ? 'paused' : 'live'}
          cash={sleeve?.cash} value={sleeve?.value} count={count} slots={rules.buy} />
        <LiveMovers strategy="hold" span={{ base: 12 }} />
        <HoldMap hold={hold} selected={selected} onSelect={onMapPick} slots={rules.buy} ruleBuy={rules.buy} />
        <HoldChart rows={rows} history={history} ui={chartUi} />
        <LastRebalance hold={hold} activity={activity} nextDate={hold.data?.next_rebalance_date} startedAt={startedAt} />
        <Positions hold={hold} rules={rules} selected={selected} onSelect={setSelected} view={view} setView={setView} scrollKey={pick} />
        <HowPicks rule={hold.data?.rule} />
        <WhyPair hold={hold} rules={rules} />
      </div>
      <WhyDrawer position={(hold.data?.positions ?? []).find((p) => p.symbol === selected) ?? null} rule={hold.data?.rule ?? null} onClose={() => setSelected(null)} />
    </>
  )
}
