import { useMemo, useRef, useState } from 'react'
import { api } from '../../api.js'
import usePolling from '../../hooks/usePolling.js'
import { useHuntPolling, useShellData, useUI, usePaletteCommands, useValueSeries } from '../../state/ShellData.jsx'
import { useInViewOnce } from '../../hooks/ui.jsx'
import { Tile, Skeleton, EmptyState, LiveMovers } from '../../components'
import { STRATEGY_KEYS } from '../../design/tokens.js'
import { ruleModel } from '../../data/cryptoRule.js'
import { Costs } from '../Reports/Costs.jsx'
import { RequestStrip } from './RequestStrip.jsx'
import { Hero } from './Hero.jsx'
import { Allocation } from './Allocation.jsx'
import { HoldFoot, StrategyTile } from './StrategyTile.jsx'
import { Performance } from './Performance.jsx'
import { MarketMap } from './MarketMap.jsx'
import { HuntGlimpse } from './HuntGlimpse.jsx'
import { Activity } from './Activity.jsx'
import { groupOf, judgeState, rebalanceWhen, performanceRows, rowsKey } from '../../data/derive.js'
import { strategyState } from '../../data/strategies.js'
import { dayMonth } from '../../utils/figures.js'
import { idleStrategies, sparkFor, withoutLines } from './model.js'
import './overview.css'

// an unfinished rebalance keeps its past date in the API: that reads "due", never a date already gone
const rebalanceTag = (hold, asOf) => {
  const w = hold?.next_rebalance_date && asOf ? rebalanceWhen(hold.next_rebalance_date, asOf) : null
  return !w ? null : w.state === 'upcoming' ? `Rebalance ${dayMonth(hold.next_rebalance_date)}` : 'Rebalance due'
}
const TAGS = (s, hold, theses, asOf, rule) => ({
  hold: ['Halal', `${s.positions_count} stocks`, rebalanceTag(hold, asOf)],
  hunt: [`${s.positions_count} positions`, theses ? `${theses.filter((t) => groupOf(t.status) === 'open').length} open ideas` : null],
  // the Crypto rule decides the words: a fixed list names its coins and says how many are held, the top-coins rule counts coins held
  crypto: rule?.fixed ? [`${s.positions_count} of ${rule.maxSlots ?? rule.coins.length} held`, rule.coinsText] : [`${s.positions_count} coins`, 'Daily'],
})[s.name].filter(Boolean)

export default function Overview() {
  const { overview, hold, crypto, settings, theses, intraday } = useShellData()
  const cryptoRule = useMemo(() => ruleModel(crypto.data?.rule), [crypto.data?.rule])
  const ui = useUI()
  const history = usePolling('history', api.getHistory)
  // the total since launch: daily closes from ten days, every market bar before that (so day one already has a line)
  const series = useValueSeries('total', history)
  const judgeRuns = useHuntPolling('judge-runs', api.getJudgeRuns)
  const activity = usePolling('activity-8', () => api.getActivity(12))
  // linked highlighting between ring, strategy tiles and chart
  const [active, setActive] = useState(null)
  // chart state (the hovered day is kept inside Performance, so a moving crosshair never re-renders this page)
  const [range, setRange] = useState('3M')
  const [lower, setLower] = useState('drawdown')
  const [hidden, setHidden] = useState({})
  const toggle = (k) => setHidden((h) => ({ ...h, [k]: !h[k] }))
  const chartUi = useMemo(() => ({ range, setRange, lower, setLower, hidden, toggle, focus: active, setFocus: setActive }), [range, lower, hidden, active])
  const [chartRef, chartSeen] = useInViewOnce()
  const [mapRef, mapSeen] = useInViewOnce()
  const [actRef, actSeen] = useInViewOnce()
  const [stratRef, stratSeen] = useInViewOnce('0px')

  // strategies switched off (a string, so a poll that changes nothing keeps every memo below)
  const offList = STRATEGY_KEYS.filter((k) => strategyState(k, overview.data, settings.data) === 'off').join()
  const offKeys = useMemo(() => (offList ? offList.split(',') : []), [offList])
  const idleList = idleStrategies(overview.data?.sleeves, offKeys).join()

  // identical polls give the identical rows array, so the chart is not touched
  const cache = useRef({ key: null, rows: null })
  const rows = useMemo(() => {
    if (series.mode === 'loading') return null
    const r = withoutLines(performanceRows(series.points), idleList ? idleList.split(',') : [])
    const k = rowsKey(r)
    if (cache.current.key !== k) cache.current = { key: k, rows: r }
    return cache.current.rows
  }, [series, idleList])

  // strategy sparklines: the API's daily line, or the since-launch market bars while the bot is young
  const sparks = useMemo(() => Object.fromEntries((overview.data?.sleeves ?? []).map((s) => [s.name, sparkFor(s, intraday.data, offKeys.includes(s.name))])),
    [overview.data?.sleeves, intraday.data, offKeys])

  const commands = useMemo(() => [
    ...['1W', '1M', '3M'].map((r) => ({ id: `r${r}`, label: `Chart: show ${r === '1W' ? 'one week' : r === '1M' ? 'one month' : 'three months'}`, keywords: 'range', run: () => setRange(r) })),
    { id: 'l1', label: 'Chart: lower pane shows drop from peak', keywords: 'drawdown', run: () => setLower('drawdown') },
    { id: 'l2', label: 'Chart: lower pane shows ahead or behind the halal list', keywords: 'spread', run: () => setLower('spread') },
    ...[['portfolio', 'portfolio'], ['hold', 'Hold'], ['hunt', 'Hunting'], ['crypto', 'Crypto'], ['bench', 'benchmark']].map(([k, n]) => ({ id: `t${k}`, label: `Chart: toggle the ${n} line`, run: () => toggle(k) })),
  ], [])
  usePaletteCommands('Overview chart', commands)

  if (overview.error && !overview.data) return <Tile eager><EmptyState tone="error" title="Cannot reach the bot" detail={overview.error.message} action={{ label: 'Try again', onClick: overview.refresh }} /></Tile>
  const o = overview.data
  if (!o) return <div className="bento"><Tile eager span={{ base: 12, xl: 8 }}><Skeleton height={340} radius={18} /></Tile><Tile eager span={{ base: 12, xl: 4 }}><Skeleton height={340} radius={18} /></Tile></div>

  const sl = Object.fromEntries((o.sleeves ?? []).map((s) => [s.name, s]))
  const stateOf = (name) => offKeys.includes(name)
  const asOf = new Date(o.as_of)
  const judge = judgeState(judgeRuns.data)
  const foot = <HoldFoot positions={hold.data?.positions} rebalanceDate={hold.data?.next_rebalance_date} />
  return (
    <div className="bento ov-overview">
      <h1 className="sr-only">Overview</h1>
      <RequestStrip />
      <Hero overview={o} series={series} daily={history.data?.points} intraday={intraday.data} paused={ui.paused} />
      <Allocation overview={o} active={active} onActive={setActive} offKeys={offList} />
      <div className="ov-strat-row bento" ref={stratRef}>
        <StrategyTile s={sl.hold} spark={sparks.hold} off={stateOf('hold')} order={2} span={{ base: 12, md: 12, xl: 6 }} wide paused={ui.paused} active={active} onActive={setActive} tags={sl.hold ? TAGS(sl.hold, hold.data, theses.data, asOf) : []} play={stratSeen} holdFoot={foot} />
        <StrategyTile s={sl.hunt} spark={sparks.hunt} off={stateOf('hunt')} order={3} span={{ base: 12, md: 6, xl: 3 }} paused={ui.paused} active={active} onActive={setActive} tags={sl.hunt ? TAGS(sl.hunt, hold.data, theses.data, asOf) : []} play={stratSeen} />
        <StrategyTile s={sl.crypto} spark={sparks.crypto} off={stateOf('crypto')} order={4} span={{ base: 12, md: 6, xl: 3 }} paused={ui.paused} active={active} onActive={setActive} tags={sl.crypto ? TAGS(sl.crypto, hold.data, theses.data, asOf, cryptoRule) : []} play={stratSeen} />
      </div>
      <LiveMovers order={5} />
      <div className="ov-wide" ref={chartRef}>
        {!rows ? <Tile eager><Skeleton height={560} radius={18} /></Tile>
          : rows.length > 1 ? <Performance rows={rows} ui={chartUi} play={chartSeen} offKeys={offKeys} />
          : <Tile eager label="Performance"><EmptyState title="No history yet" /></Tile>}
      </div>
      <div className="ov-map-slot" ref={mapRef} style={{ '--c-xl': 7 }}>{hold.data ? <MarketMap positions={hold.data.positions} play={mapSeen} /> : <Tile eager><Skeleton height={420} radius={18} /></Tile>}</div>
      <HuntGlimpse theses={theses} judge={judge} cash={sl.hunt?.cash} share={sl.hunt?.share_pct} />
      <Costs compact />
      <div className="ov-wide" ref={actRef}><Activity items={activity.data} judgeRuns={judgeRuns.data} now={new Date(o.as_of)} play={actSeen} /></div>
    </div>
  )
}
