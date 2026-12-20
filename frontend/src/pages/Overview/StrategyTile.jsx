import { memo } from 'react'
import { motion } from 'motion/react'
import { NavLink } from 'react-router-dom'
import { Tile, BigNumber, Delta, Pill, StatePill, Sparkline, LiveLine } from '../../components'
import { useNow, useStill } from '../../hooks/ui.jsx'
import { STRATEGY_LABEL, STRATEGY_PATH } from '../../design/tokens.js'
import { finiteNumber } from '../../utils/format.js'
import { rebalanceWhen } from '../../data/derive.js'
import { countdown, money, num, pct } from '../../utils/figures.js'
import { botPausedLabel, pausedLabel } from '../../data/strategies.js'
import { tileRelative } from './model.js'

function ShareRing({ value, size = 56, delay = 0.6 }) {
  const still = useStill()
  const v = finiteNumber(value)
  const stroke = 5, r = (size - stroke) / 2, c = 2 * Math.PI * r
  return (
    <div className="ov-sring" style={{ width: size, height: size }}>
      <svg width={size} height={size} style={{ transform: 'rotate(-90deg)', overflow: 'visible' }} aria-hidden="true">
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="rgb(255 255 255 / 0.08)" strokeWidth={stroke} />
        <motion.circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="var(--s)" strokeWidth={stroke} strokeLinecap="round" strokeDasharray={c}
          initial={still ? false : { strokeDashoffset: c }} animate={{ strokeDashoffset: c * (1 - (v ?? 0) / 100) }} transition={{ delay, duration: 1.4, ease: [0.16, 1, 0.3, 1] }} style={{ filter: 'drop-shadow(0 0 6px var(--s))' }} />
      </svg>
      <span className="ov-sring-num mono">{v == null ? '–' : `${Math.round(v)}%`}</span>
    </div>
  )
}

function Metric({ label, children }) {
  return <div className="ov-smetric"><dt className="ov-smetric-label">{label}</dt><dd className="ov-smetric-value">{children}</dd></div>
}

/** Hold only: the time to the next rebalance, and the best and worst stock. A leaf, so the one-second clock re-renders only this. */
function HoldFoot({ positions, rebalanceDate }) {
  const now = useNow()
  const ranked = [...(positions ?? [])].filter((p) => finiteNumber(p.pnl_pct) != null).sort((a, b) => b.pnl_pct - a.pnl_pct)
  const best = ranked[0], worst = ranked.length > 1 ? ranked.at(-1) : null
  const when = rebalanceWhen(rebalanceDate, now)
  return (
    <dl className="ov-strat-foot">
      {when && <div><dt title="The monthly check where Hold sells what dropped out and buys what moved in">Next rebalance</dt><dd className="mono">{when.state === 'now' ? 'due now' : `in ${countdown(when.at.getTime() - now.getTime(), false)}`}</dd></div>}
      {best && <div><dt>Best stock</dt><dd className="mono"><b>{best.symbol}</b> <span className="up">{pct(best.pnl_pct, 1)}</span></dd></div>}
      {worst && <div><dt>Worst stock</dt><dd className="mono"><b>{worst.symbol}</b> <span className={worst.pnl_pct < 0 ? 'down' : 'up'}>{pct(worst.pnl_pct, 1)}</span></dd></div>}
    </dl>
  )
}

/** One strategy: value, share, return, points against benchmark, drop from peak, sparkline, state.
    `spark` is the line to draw (the API's daily sparkline, or the since-launch market bars while the bot is young; see model.js). */
export const StrategyTile = memo(function StrategyTile({ s, spark: line, off = false, order, span, wide, paused, active, onActive, tags, play, holdFoot }) {
  if (!s) return null
  const drop = finiteNumber(s.drawdown_pct)
  const missing = finiteNumber(s.value) == null
  const spark = line ?? s.sparkline ?? []
  return (
    <Tile eager order={order} strategy={s.name} tilt label={`${STRATEGY_LABEL[s.name]} strategy`} span={span} className={`ov-strat ${wide ? 'ov-strat--wide' : ''} ${active === s.name ? 'is-linked' : ''} ${off ? 'is-off' : ''}`}>
      <div className="ov-strat-wash" aria-hidden="true" />
      <div className="ov-strat-head" onPointerEnter={() => onActive(s.name)} onPointerLeave={() => onActive(null)}>
        <div className="ov-strat-id">
          <div className="ov-strat-name-row">
            <i className="ov-strat-dot" aria-hidden="true" />
            <h3 className="display-tight ov-strat-name"><NavLink to={STRATEGY_PATH[s.name]}>{STRATEGY_LABEL[s.name]}</NavLink></h3>
            <StatePill state={off ? 'off' : s.state} paused={paused && !off} label={off ? undefined : s.state === 'paused' ? pausedLabel(s.state_reason) : paused ? botPausedLabel : undefined} />
            {missing && <Pill tone="warn">price missing</Pill>}
          </div>
          <ul className="ov-strat-tags" aria-label="About this strategy">{tags.map((t) => <li key={t}><Pill tone={s.name}>{t}</Pill></li>)}</ul>
        </div>
        <ShareRing value={off ? null : s.share_pct} size={wide ? 60 : 52} delay={0.5 + order * 0.08} />
      </div>
      <div className="ov-strat-main" onPointerEnter={() => onActive(s.name)} onPointerLeave={() => onActive(null)}>
        <div className="ov-strat-left">
          <div className="ov-strat-value"><BigNumber text={money(s.value)} size="xl" delay={0.4 + order * 0.08} duration={1.3} currency="raised" glow /></div>
          {!off && <LiveLine scope={s.name} size="sm" />}
          <dl className="ov-strat-metrics">
            <Metric label="Return"><Delta value={s.return_pct} kind="pct" digits={1} size="lg" /></Metric>
            <Metric label="Ahead or behind"><Delta value={tileRelative(s)} kind="pts" size="lg" /></Metric>
            <Metric label="From peak">{drop == null ? <span className="mono flat ov-strat-peak">{num(null)}</span> : drop < 0.05 ? <span className="mono flat ov-strat-peak">At peak</span> : <Delta value={-drop} kind="pct" digits={1} size="lg" />}</Metric>
          </dl>
          {holdFoot}
        </div>
        <div className="ov-strat-spark"><Sparkline data={spark} color="var(--s)" height={wide ? 150 : 64} baseline={spark[0]} delay={0.6 + order * 0.1} play={play} /></div>
      </div>
    </Tile>
  )
})
export { HoldFoot }
