import { memo, useMemo } from 'react'
import { NavLink } from 'react-router-dom'
import { api } from '../../api.js'
import usePolling from '../../hooks/usePolling.js'
import { useShellData } from '../../state/ShellData.jsx'
import { Tile, TileHeader, Pill, BigNumber, DataTable, StrategyBadge, EmptyState, Skeleton } from '../../components'
import { STRATEGY_VARS } from '../../design/tokens.js'
import { money, price, relDay } from '../../utils/figures.js'
import { useNow } from '../../hooks/ui.jsx'
import { costsModel, measuredWords, pctWords } from './costs.js'
import './costs.css'

const usd = (v) => (v == null ? '–' : money(v, 2))
const NOTE = 'Quotes come from one US exchange, so these estimates lean high.'
const EXPLAIN = 'When the bot sends an order it saves the price buyers were offering and the price sellers were asking. The gap is a real cost of trading, and a real-money order typically pays about half of it. Paper trading often hides this.'

/** The orders, newest first, with the quoted prices and what each cost in dollars. */
function OrdersTable({ orders }) {
  const now = useNow()
  const columns = useMemo(() => [
    { key: 'at', label: 'When', sortable: true, mono: true, sortValue: (r) => r.at?.getTime() ?? 0, render: (r) => (r.at ? relDay(r.at, now) : '–') },
    { key: 'strategy', label: 'Strategy', sortable: true, hideBelow: 700, render: (r) => <StrategyBadge strategy={r.strategy} size="sm" /> },
    { key: 'symbol', label: 'Stock', sortable: true, render: (r) => <b className="mono">{r.symbol}</b> },
    { key: 'side', label: 'Side', sortable: true, render: (r) => <Pill tone={r.side === 'buy' ? 'up' : 'down'}>{r.side === 'buy' ? 'Bought' : 'Sold'}</Pill> },
    { key: 'price', label: 'Price paid', align: 'right', sortable: true, render: (r) => price(r.price) },
    { key: 'bid', label: <span title="The best price a buyer was offering">Buyers offered</span>, align: 'right', hideBelow: 640, render: (r) => (r.bid == null ? '–' : price(r.bid)) },
    { key: 'ask', label: <span title="The best price a seller was asking">Sellers asked</span>, align: 'right', hideBelow: 640, render: (r) => (r.ask == null ? '–' : price(r.ask)) },
    { key: 'cost', label: <span title="What this order paid above (buying) or below (selling) the middle of those two prices">Cost</span>, align: 'right', sortable: true, sortValue: (r) => r.costUsd, render: (r) => (r.measured
      ? <span className="mono">{usd(r.costUsd)}<small className="cs-small">{pctWords(r.costPct)}</small></span> : <span className="cs-none" title={r.unmeasuredTitle}>{r.unmeasuredLabel}</span>) },
  ], [now])
  return <DataTable caption="Orders and what they cost" columns={columns} rows={orders} rowKey="id" dense pageKey="costs-orders" />
}

/**
 * "What trading costs": what these trades would likely cost with real money, from the quotes saved with each order. Shared by Reports (full) and
 * Overview (compact). Costs are in dollars and percent. Empty state names the next monthly check from the real Hold data.
 */
export const Costs = memo(function Costs({ compact = false, order = 0 }) {
  const { hold } = useShellData()
  const poll = usePolling('costs', api.getCosts)
  const m = useMemo(() => (poll.data ? costsModel(poll.data, hold.data?.next_rebalance_date) : null), [poll.data, hold.data?.next_rebalance_date])
  const failed = poll.error && !poll.data
  const loading = !poll.data && !poll.error
  return (
    <Tile eager order={order} calm strategy={compact ? undefined : 'hold'} label="What trading costs" span={{ base: 12 }} className={`cs ${compact ? 'cs--compact' : 'rp-costs'}`}>
      <TileHeader kicker="With real money" title="What trading costs"
        aside={compact ? <NavLink to="/reports" className="ov-more-link">Details {'→'}</NavLink> : m && !m.empty ? <Pill tone="neutral">{measuredWords(m.overall).replace(/;.*$/, '.').replace(/\.$/, '')}</Pill> : null} />
      {!compact && <p className="cs-what">{EXPLAIN}</p>}
      {failed ? <EmptyState compact tone="error" title="The costs could not load" detail={poll.error.message} action={{ label: 'Try again', onClick: poll.refresh }} />
        : loading ? <Skeleton height={compact ? 64 : 140} radius={14} />
        : !m ? null
        : m.empty ? (
          <div className="cs-empty"><p>{m.emptyWords}</p>{m.overall.orders > 0 && <p className="cs-sub">{measuredWords(m.overall)}</p>}</div>
        ) : (
          <>
            <div className="cs-head">
              <div className="cs-big"><span className="label">About, with real money</span><BigNumber text={usd(m.overall.usd)} size={compact ? 'lg' : 'xl'} delay={0.3} duration={1.1} /></div>
              <p className="cs-headline">{m.headline}</p>
            </div>
            <p className="cs-sub">{measuredWords(m.overall)}</p>
            {!compact && (
              <>
                {m.strategies.length > 0 && (
                  <ul className="cs-strats">
                    {m.strategies.map((s) => (
                      <li key={s.key} className="cs-strat" style={STRATEGY_VARS[s.key]}>
                        <StrategyBadge strategy={s.key} />
                        {s.known ? <><b className="mono">{usd(s.usd)}</b><span className="cs-strat-sub">on {money(s.traded, 0)} traded: {pctWords(s.pct)}</span></> : <span className="cs-strat-sub">No measured orders yet</span>}
                        <span className="cs-strat-n">{measuredWords(s)}</span>
                      </li>
                    ))}
                  </ul>
                )}
                {m.overall.paperUsd != null && <p className="cs-paper">The paper fills actually paid {usd(m.overall.paperUsd)} against the middle price, so paper trading shows only part of this cost.</p>}
                {m.gaps.length > 0 && (
                  <div className="cs-gaps"><span className="label">Widest gaps</span><ul>{m.gaps.map((g) => <li key={g.symbol} className="cs-gap"><b className="mono">{g.symbol}</b><span className="mono">{pctWords(g.pct)}</span></li>)}</ul></div>
                )}
                <OrdersTable orders={m.orders} />
              </>
            )}
          </>
        )}
      {!compact && <p className="cs-note">{NOTE}</p>}
    </Tile>
  )
})
