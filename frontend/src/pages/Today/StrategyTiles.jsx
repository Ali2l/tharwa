import { memo } from 'react'
import { Tile, StrategyBadge, StatePill, BigNumber, Delta, Skeleton } from '../../components'
import { strategyCard } from '../../data/console.js'
import { money } from '../../utils/figures.js'

const Card = memo(function Card({ row, isToday, order, paused }) {
  const c = strategyCard(row, isToday)
  const off = c.state === 'off'
  return (
    <Tile eager order={order} strategy={c.key} label={`${c.key} today`} span={{ base: 12, md: 4 }} className={`today-strat ${off ? 'is-off' : ''}`}>
      <header className="today-strat-head">
        <StrategyBadge strategy={c.key} size="lg" />
        <StatePill state={c.state} paused={paused} />
      </header>
      <div className="today-strat-value">
        <div className="label">{c.valueLabel}</div>
        {c.value == null ? <span className="display-tight today-strat-none">Not known yet</span>
          : <BigNumber text={money(c.value, 0)} size="xl" delay={0.35 + order * 0.1} stagger={0.05} duration={1.1} currency="raised" />}
      </div>
      <div className="today-strat-foot">
        {off ? <span className="today-strat-quiet">Not trading</span>
          : c.change != null ? <><Delta value={c.change} kind="money" digits={Math.abs(c.change) >= 1000 ? 0 : 2} size="lg" arrow /><Delta value={c.changePct} kind="pct" digits={2} /><span className="today-strat-when">{isToday ? 'today' : 'that day'}</span></>
          : <span className="today-strat-quiet">{c.note ?? 'No change known'}</span>}
      </div>
    </Tile>
  )
})

/** Hold, Hunting and Crypto: value, change and state for the day. */
export function StrategyTiles({ rows, isToday, loading, paused }) {
  if (loading || !rows?.length) {
    return [0, 1, 2].map((i) => <Tile key={i} eager order={2 + i} span={{ base: 12, md: 4 }} className="today-strat"><Skeleton height={150} radius={18} /></Tile>)
  }
  return rows.map((r, i) => <Card key={r.strategy} row={r} isToday={isToday} order={2 + i} paused={paused} />)
}
