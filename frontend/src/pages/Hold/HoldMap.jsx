import { memo, useMemo } from 'react'
import { motion } from 'motion/react'
import { Tile, TileHeader, HeatMap, HeatLegend, Pill, EmptyState, Skeleton } from '../../components'
import { useInViewOnce, useStill } from '../../hooks/ui.jsx'
import { finiteNumber } from '../../utils/format.js'
import { money, num, pct, price, signedMoney } from '../../utils/figures.js'
import { HOLD_SECTOR_ORDER, asPct, flagLabel, holdSectorOf } from './derive.js'

// same colour domain as the Overview map, so a stock has the same colour on both pages
const DOMAIN = 12
const HEIGHT = { base: 520, md: 480 }

/**
 * The Hold market map at full size: every stock as a tile, area = weight, colour = profit or loss since bought
 * (the API has no per-stock daily change; the "Since bought" pill says so). Clicking a stock selects its row in the table.
 */
export const HoldMap = memo(function HoldMap({ hold, selected, onSelect, slots, ruleBuy }) {
  const [ref, seen] = useInViewOnce('0px')
  const positions = hold.data?.positions
  const all = positions ?? []
  // a stock without a price has no weight or result: it cannot be sized or coloured honestly, so it is counted, not drawn
  const items = useMemo(() => all.filter((p) => p?.symbol && finiteNumber(p.weight_pct) > 0 && finiteNumber(p.pnl_pct) != null)
    .map((p) => ({ id: p.symbol, label: p.symbol, group: holdSectorOf(p.symbol), weight: finiteNumber(p.weight_pct), change: finiteNumber(p.pnl_pct), sub: money(p.value), p })), [all])
  const hidden = all.length - items.length
  const up = items.filter((i) => i.change > 0).length
  const down = items.filter((i) => i.change < 0).length
  const failed = hold.error && !hold.data
  return (
    <Tile eager order={2} strategy="hold" calm label="Hold market map" span={{ base: 12 }} className="hold-map-tile" id="hold-map">
      <TileHeader kicker="What Hold owns" title="Market map"
        aside={items.length ? (
          <>
            <Pill tone="hold">{items.length} stocks</Pill>
            {up > 0 && <Pill tone="up">{up} up</Pill>}
            {down > 0 && <Pill tone="down">{down} down</Pill>}
            {hidden > 0 && <Pill tone="warn">{hidden} without price</Pill>}
            <Pill tone="neutral">Since bought</Pill>
            <span className="hold-map-scale"><HeatLegend domain={DOMAIN} format={(n) => pct(n, 0)} /></span>
          </>
        ) : null} />
      <div className="hold-map-body" ref={ref}>
        {failed ? <EmptyState tone="error" title="Stocks could not load" detail={hold.error.message} action={{ label: 'Try again', onClick: hold.refresh }} />
          : !hold.data ? <Skeleton height={480} radius={18} />
          : items.length ? (
            <HeatMap items={items} groups={HOLD_SECTOR_ORDER} domain={DOMAIN} spotlightId={selected} height={HEIGHT} play={seen} formatChange={(n) => pct(n, 1)} onSelect={(it) => onSelect(it.id)}
              renderTip={(it) => <Tip p={it.p} group={it.group} ruleBuy={ruleBuy} />} />
          ) : all.length ? <EmptyState title="No prices yet" detail={`${all.length} stocks held`} />
          : <Ghost slots={slots} />}
      </div>
    </Tile>
  )
})

function Tip({ p, group, ruleBuy }) {
  const roe = asPct(p.roe), mom = asPct(p.momentum)
  const kept = finiteNumber(p.rank) != null && p.rank > ruleBuy
  return (
    <>
      <div className="hm-tip-head"><b>{p.symbol}</b><span>{group}</span><span className="hold-tip-rank mono">#{p.rank ?? '–'}{kept ? ' · kept' : ''}</span></div>
      <dl>
        <dt title="Its share of everything Hold owns">Share</dt><dd>{num(p.weight_pct, 2)}%</dd>
        <dt>Value</dt><dd>{money(p.value, 0)}</dd>
        <dt>Since bought</dt><dd className={p.pnl_pct >= 0 ? 'up' : 'down'}>{pct(p.pnl_pct, 1)} · {signedMoney(p.pnl, 0)}</dd>
        <dt>Price · cost</dt><dd>{price(p.last_price)} · {price(p.avg_cost)}</dd>
        <dt title="Profit earned on the owners’ money, from company filings">Quality</dt><dd className={roe == null ? 'warn' : undefined}>{roe == null ? 'missing' : `${num(roe, 1)}%`}</dd>
        <dt title="Price change over the last 12 months, ignoring the latest month">12-month trend</dt><dd className={mom == null ? 'warn' : undefined}>{mom == null ? 'missing' : pct(mom, 1)}</dd>
      </dl>
      {p.flags?.length > 0 && <div className="hold-tip-flags">{p.flags.map((f) => <Pill key={f} tone="warn">{flagLabel(f)}</Pill>)}</div>}
    </>
  )
}

/** Just launched: the empty slots the first rebalance will fill (decorative), with the plain state on top. */
function Ghost({ slots }) {
  const still = useStill()
  const n = Math.max(1, Math.min(40, slots ?? 25))
  return (
    <div className="hold-ghost">
      <div className="hold-ghost-grid" aria-hidden="true">
        {Array.from({ length: n }, (_, i) => (
          <motion.i key={i} initial={still ? false : { opacity: 0, scale: 0.9 }} animate={{ opacity: 1, scale: 1 }} transition={{ delay: 0.3 + i * 0.025, duration: 0.5, ease: [0.16, 1, 0.3, 1] }} />
        ))}
      </div>
      <div className="hold-ghost-label">
        <EmptyState compact title="No stocks yet" detail={`${n} slots`} />
      </div>
    </div>
  )
}
