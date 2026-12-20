import { useCallback, useMemo, useRef, useState } from 'react'
import { api } from '../../api.js'
import { useJump } from '../../hooks/jump.js'
import usePolling from '../../hooks/usePolling.js'
import { useShellData, useUI, usePaletteCommands, useValueSeries } from '../../state/ShellData.jsx'
import { useInViewOnce, useStill } from '../../hooks/ui.jsx'
import { PageHeader, Tile, TileHeader, Pill, StatePill, StrategyControl, EmptyState, Skeleton } from '../../components'
import { accountBadge, botPausedLabel, pausedLabel, shareLabel } from '../../data/strategies.js'
import { dayMove } from '../../data/series.js'
import { finiteNumber } from '../../utils/format.js'
import { Hero } from './Hero.jsx'
import { RunClock } from './RunClock.jsx'
import { CoinField } from './CoinField.jsx'
import { FixedCoins } from './FixedCoins.jsx'
import { coinCards, ruleChips, ruleModel, slotPlan } from '../../data/cryptoRule.js'
import { Slots } from './Slots.jsx'
import { LastRun } from './LastRun.jsx'
import { Performance, StartLine } from './Performance.jsx'
import { Account } from './Account.jsx'
import { executionLabel } from '../../data/account.js'
import { coinOf, cryptoRows, cryptoRowsKey, readings, runLate } from './derive.js'
import './crypto.css'

/** The Crypto page: the daily trend rule, on the top coins or on a short fixed list (whichever `rule` says). */
export default function Crypto() {
  const { overview, crypto, settings, intraday } = useShellData()
  const ui = useUI()
  const still = useStill()
  const history = usePolling('crypto-history', () => api.getSleeveHistory('crypto'))
  // the hero line: the daily history from ten days, every market bar since launch before that (real values only)
  const line = useValueSeries('crypto', history)
  const startedAt = overview.data?.total?.started_at
  const day = useMemo(() => dayMove({ key: 'crypto', daily: history.data?.points, intraday: intraday.data, launchAt: startedAt }), [history.data, intraday.data, startedAt])
  const activity = usePolling('crypto-activity', () => api.getActivity(100))
  // every daily run the bot has made (newest first), from the activity feed; the last run alone is also in the crypto data
  const runs = useMemo(() => {
    const seen = new Set()
    // the stored report has the coins; when a row has none, the counts in its sentence ("bought 2, sold 1") still say what happened
    const one = (a) => {
      const r = a.detail?.report
      if (r?.date) return r
      const n = (w) => Number(new RegExp(`${w} (\\d+)`).exec(a.text ?? '')?.[1] ?? 0)
      return { date: String(a.at).slice(0, 10), buys: [], sells: [], nBuy: n('bought'), nSell: n('sold') }
    }
    return (activity.data ?? []).filter((a) => a.kind === 'daily_run').map(one)
      .filter((r) => !seen.has(r.date) && seen.add(r.date)).sort((x, y) => String(y.date).localeCompare(String(x.date)))
  }, [activity.data])
  // the coin lit in both the market mood field and the slots
  const [focus, setFocus] = useState(null)
  // chart state (the hovered day is kept inside Performance)
  const [range, setRange] = useState('3M')
  const [lower, setLower] = useState('drawdown')
  const [hidden, setHidden] = useState({})
  const [lineFocus, setLineFocus] = useState(null)
  const toggle = useCallback((k) => setHidden((h) => ({ ...h, [k]: !h[k] })), [])
  const chartUi = useMemo(() => ({ range, setRange, lower, setLower, hidden, toggle, focus: lineFocus, setFocus: setLineFocus }), [range, lower, hidden, lineFocus, toggle])
  const [coinsRef, coinsSeen] = useInViewOnce('0px')
  const [lowerRef, lowerSeen] = useInViewOnce()
  const [chartRef, chartSeen] = useInViewOnce()

  // the performance chart compares the strategy with Bitcoin and the coin basket, which exist only in the daily rows:
  // it is drawn from the second daily reading on (one reading is only the 100 baseline: shown as the starting line)
  const cache = useRef({ key: null, rows: null })
  const rows = useMemo(() => {
    if (!history.data) return null
    const r = readings(history.data.points, 'value') > 1 ? cryptoRows(history.data.points) : []
    const k = cryptoRowsKey(r)
    if (cache.current.key !== k) cache.current = { key: k, rows: r }
    return cache.current.rows
  }, [history.data])

  const o = overview.data
  const c = crypto.data
  const badge = o ? {
    label: executionLabel(c?.execution, o),
    tone: c?.execution === 'alpaca_paper' || c?.execution === 'simulated' ? 'warn' : accountBadge(o).tone,
  } : null
  const cfg = settings.data?.crypto_swing
  const sleeve = o?.sleeves?.find((s) => s.name === 'crypto')
  const enabled = c?.enabled ?? sleeve?.enabled ?? cfg?.enabled
  const status = enabled === false ? 'off' : ui.paused || sleeve?.state === 'paused' ? 'paused' : 'active'
  const sleevePaused = sleeve?.state === 'paused'
  const positions = c?.positions
  const universe = c?.universe
  const rule = useMemo(() => ruleModel(c?.rule, { maxSlots: cfg?.max_positions, slotPct: cfg?.slot_pct }), [c?.rule, cfg?.max_positions, cfg?.slot_pct])
  const cards = useMemo(() => (rule.fixed ? coinCards(rule, universe, positions) : []), [rule, universe, positions])
  const plan = useMemo(() => (rule.fixed ? slotPlan(cards) : undefined), [rule.fixed, cards])
  const maxSlots = rule.maxSlots
  const used = (positions ?? []).length
  const runAt = cfg?.run_after_utc ?? null

  const jump = useCallback((pair) => {
    setFocus(pair)
    setTimeout(() => {
      const el = document.getElementById(`crypto-coin-${coinOf(pair)}`)
      el?.scrollIntoView({ behavior: still ? 'auto' : 'smooth', block: 'center' })
      el?.focus({ preventScroll: true })
    }, 120)
  }, [still])

  const commands = useMemo(() => [
    ...['1W', '1M', '3M'].map((r) => ({ id: `cr-r${r}`, label: `Crypto chart: show ${r === '1W' ? 'one week' : r === '1M' ? 'one month' : 'three months'}`, keywords: 'range', run: () => setRange(r) })),
    { id: 'cr-l1', label: 'Crypto chart: lower pane shows drop from peak', keywords: 'drawdown', run: () => setLower('drawdown') },
    { id: 'cr-l2', label: 'Crypto chart: lower pane shows versus coin basket', keywords: 'benchmark spread', run: () => setLower('basket') },
    { id: 'cr-l3', label: 'Crypto chart: lower pane shows versus Bitcoin', keywords: 'btc spread', run: () => setLower('btc') },
  ], [])
  usePaletteCommands('Crypto', commands)
  // the palette's "jump to coin" (any page): light the coin in the field and the slots, and bring it into view
  useJump('coin', jump)

  const header = (
    <PageHeader title="Crypto" strategy="crypto"
      meta={<>
        {status === 'off' ? <StatePill state="off" /> : (sleevePaused ? <StatePill state="paused" label={pausedLabel(sleeve?.state_reason)} /> : <StatePill state="active" paused={ui.paused} label={ui.paused ? botPausedLabel : undefined} />)}
        {(() => { const chips = ruleChips(rule, universe?.length, finiteNumber(cfg?.universe_size)); return [chips[0], `Daily · ${runAt ?? '–'} UTC`, ...chips.slice(1)].map((t) => <Pill key={t} tone="crypto">{t}</Pill>) })()}
        {shareLabel(sleeve?.share_pct) && <Pill tone="neutral">{shareLabel(sleeve.share_pct)}</Pill>}
      </>}
      actions={<StrategyControl strategy="crypto" />} />
  )
  if ((overview.error && !o) || (crypto.error && !c)) {
    const err = crypto.error ?? overview.error
    return (
      <>
        {header}
        <Tile eager label="Crypto"><EmptyState tone="error" title={err?.status === 503 ? 'Crypto data is off' : 'Cannot reach the bot'} detail={err?.message} action={{ label: 'Try again', onClick: () => { overview.refresh(); crypto.refresh() } }} /></Tile>
      </>
    )
  }
  if (!o) {
    return (
      <>
        {header}
        <div className="bento"><Tile eager span={{ base: 12, xl: 8 }}><Skeleton height={380} radius={18} /></Tile><Tile eager span={{ base: 12, xl: 4 }}><Skeleton height={380} radius={18} /></Tile></div>
      </>
    )
  }

  return (
    <>
      {header}
      <div className="bento crypto-page">
        <Hero sleeve={sleeve} line={line} points={history.data?.points} day={day} asOf={o.as_of} startedAt={startedAt} cashOnly={c ? used === 0 : null} badge={badge} status={status} uiPaused={ui.paused} />
        <RunClock runAt={runAt} status={status} late={status !== 'off' && runLate(c?.last_run, new Date(o.as_of), cfg)} used={used} maxSlots={maxSlots} cash={sleeve?.cash} value={sleeve?.value} drawdown={sleeve?.drawdown_pct} pauseAt={cfg?.drawdown_pause_pct} play />
        <div className="crypto-wide" ref={coinsRef}>
          {rule.fixed ? <FixedCoins cards={cards} rule={rule} loading={!c} status={status} focus={focus} onFocus={setFocus} play={coinsSeen} />
            : <CoinField universe={universe} positions={positions} loading={!c} status={status} focus={focus} onFocus={setFocus} play={coinsSeen} />}
        </div>
        <div className="crypto-pair bento" ref={lowerRef}>
          <Slots positions={positions} maxSlots={maxSlots} slotPct={rule.slotPct} loading={!c} off={status === 'off'} focus={focus} onFocus={setFocus} play={lowerSeen} plan={plan} rule={rule} />
          <LastRun fixed={rule.fixed} run={c?.last_run} runs={runs} loading={!c} coins={universe?.length || null} asOf={o.as_of} runAt={runAt} pool={cfg?.market_cap_pool} cfg={cfg} off={status === 'off'} play={lowerSeen} />
        </div>
        {c?.execution === 'alpaca_paper' && c.account && <Account account={c.account} reservedCash={c.reserved_cash} />}
        <div className="crypto-wide" ref={chartRef}>
          {!rows ? <Tile><Skeleton height={520} radius={18} /></Tile>
            : rows.length ? <Performance rows={rows} ui={chartUi} run={c?.last_run} runs={runs} play={chartSeen} />
            : readings(history.data?.points, 'value') === 1 ? <StartLine point={history.data.points.find((p) => finiteNumber(p.value) > 0)} runAt={runAt} off={status === 'off'} play={chartSeen} />
            : <Tile label="Crypto performance" strategy="crypto"><TileHeader kicker="Crypto · Bitcoin · coin basket" title="Performance" /><EmptyState title="No history yet" /></Tile>}
        </div>
      </div>
    </>
  )
}
