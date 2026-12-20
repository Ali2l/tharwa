import { useMemo } from 'react'
import { useShellData } from '../state/ShellData.jsx'
import { STRATEGY_LABEL } from '../design/tokens.js'
import { TERMS } from '../data/glossary.js'
import { hasMovers, liveMovers } from '../data/live.js'
import { signedMoney } from '../utils/figures.js'
import { Tile, TileHeader } from './Tile.jsx'
import { Delta } from './Delta.jsx'
import './LiveMovers.css'

function Column({ title, rows, showStrategy }) {
  if (!rows.length) return null
  return (
    <div className="lm-col">
      <h3 className="label lm-col-title">{title}</h3>
      <ul className="lm-list">
        {rows.map((r) => (
          <li key={`${r.strategy}-${r.symbol}`} className="lm-row">
            <b className="lm-sym mono">{r.symbol}</b>
            {showStrategy && r.strategy && <span className="lm-strat">{STRATEGY_LABEL[r.strategy] ?? r.strategy}</span>}
            <Delta value={r.pct} kind="pct" digits={2} arrow className="lm-pct" />
            <span className="lm-usd mono">{r.usd == null ? '' : signedMoney(r.usd, Math.abs(r.usd) < 100 ? 2 : 0)}</span>
          </li>
        ))}
      </ul>
    </div>
  )
}

/**
 * "Today's movers": the best and worst holdings right now, from the live estimate. Estimates only, never saved.
 * Draws nothing when there is nothing to show (no answer, market closed with nothing live, no movers).
 * Props: strategy (narrow to one strategy, e.g. 'hold'), span, order.
 */
export function LiveMovers({ strategy = null, span = { base: 12 }, order = 0, className = '' }) {
  const { live } = useShellData()
  const movers = useMemo(() => liveMovers(live.data, { strategy }), [live.data, strategy])
  if (!hasMovers(movers)) return null
  return (
    <Tile eager order={order} calm strategy={strategy ?? undefined} label="Today’s movers" span={span} className={`lm ${className}`}>
      <TileHeader kicker={`${TERMS.rightNow.label} · ${TERMS.estimate.label}`} title="Today’s movers" />
      <p className="lm-what">The best and worst {strategy ? `${STRATEGY_LABEL[strategy]} holdings` : 'holdings'} since the last close, from current prices.</p>
      <div className="lm-cols">
        <Column title="Up most" rows={movers.best} showStrategy={!strategy} />
        <Column title="Down most" rows={movers.worst} showStrategy={!strategy} />
      </div>
    </Tile>
  )
}
