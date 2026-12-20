import { memo, useMemo } from 'react'
import { motion } from 'motion/react'
import { Tile, TileHeader, BigNumber, Delta, Pill, Skeleton } from '../../components'
import { useStill } from '../../hooks/ui.jsx'
import { finiteNumber } from '../../utils/format.js'
import { money, num, price, qty } from '../../utils/figures.js'
import { coinOf } from './derive.js'
import { slotCount } from '../../data/cryptoRule.js'

const pad = (n) => String(n).padStart(2, '0')

/**
 * The positions as slots: every filled slot shows the coin, its value and its profit or loss since bought; the free ones stay
 * visibly empty. Largest position first. Hover or focus a slot to light the same coin in the market mood field.
 * Nothing held (all slots free): the sockets shrink to a compact rack and the tile says what fills them, in the rule's own terms
 * (a coin is bought when its trend turns up, one slot each, and sold when it turns down).
 */
export const Slots = memo(function Slots({ positions, maxSlots, slotPct, loading, off, focus, onFocus, play, plan, rule }) {
  const still = useStill()
  const held = useMemo(() => [...(positions ?? [])].sort((a, b) => (finiteNumber(b.value) ?? -1) - (finiteNumber(a.value) ?? -1)), [positions])
  const max = finiteNumber(maxSlots)
  // a fixed list: one slot per followed coin, each naming its coin; otherwise as many slots as the rule allows, filled largest first
  const total = plan ? Math.max(plan.length, slotCount(max, 0)) : slotCount(max, held.length)
  const heldCount = plan ? plan.filter((x) => x.position).length : held.length
  const free = max == null ? null : Math.max(0, max - heldCount)
  const idle = !plan && !loading && max != null && held.length === 0
  const few = total > 0 && total <= 3
  const each = finiteNumber(slotPct)
  const buyWords = rule?.buyWords ?? 'a coin whose trend turns up'
  const sellWords = rule?.sellWords ?? 'when it turns down'
  return (
    <Tile order={3} strategy="crypto" span={{ base: 12, xl: 7 }} label="Positions" className={`crypto-slots-tile ${idle ? 'is-idle' : ''} ${few ? 'is-few' : ''}`}>
      <TileHeader kicker="Positions" title="Slots"
        aside={<><Pill tone="crypto" dot>{max == null ? `${heldCount} used` : `${heldCount} of ${max} used`}</Pill>{free != null && <Pill tone="neutral">{free} {plan ? 'waiting' : 'free'}</Pill>}{idle || plan ? each != null && <Pill tone="neutral">{num(each, 0)}% each</Pill> : <Pill tone="neutral">Since bought</Pill>}</>} />
      {loading && !held.length ? <div className="crypto-slots">{Array.from({ length: total || 10 }, (_, i) => <Skeleton key={i} height={118} radius={14} />)}</div> : (
        <ol className={`crypto-slots ${idle ? 'is-idle' : ''}`} style={few ? { '--cols': total } : undefined} onPointerLeave={() => onFocus(null)}>
          {Array.from({ length: total }, (_, i) => {
            const slotP = plan ? plan[i] : null
            const p = plan ? slotP?.position : held[i]
            const delay = 0.2 + i * 0.06
            if (!p) {
              return (
                <motion.li key={`free-${i}`} className="crypto-slot is-free" aria-label={slotP ? `${slotP.name}: waiting` : `Slot ${i + 1}: free`}
                  initial={still ? false : { opacity: 0, y: 10 }} animate={{ opacity: play ? 1 : 0, y: play ? 0 : 10 }} transition={{ delay, duration: 0.5, ease: [0.16, 1, 0.3, 1] }}>
                  <span className="crypto-slot-no mono">{slotP ? <b className="crypto-slot-name display-tight">{slotP.name}</b> : pad(i + 1)}</span>
                  <span className="crypto-slot-free">{slotP ? 'Waiting' : 'Free'}</span>
                </motion.li>
              )
            }
            const sym = slotP ? slotP.name : coinOf(p.pair)
            const missing = finiteNumber(p.value) == null
            const pl = finiteNumber(p.pnl_pct)
            return (
              <motion.li key={p.pair} className={`crypto-slot is-held ${pl == null ? '' : pl < 0 ? 'is-loss' : 'is-gain'} ${focus === p.pair ? 'is-focus' : ''}`}
                initial={still ? false : { opacity: 0, y: 10 }} animate={{ opacity: play ? 1 : 0, y: play ? 0 : 10 }} transition={{ delay, duration: 0.5, ease: [0.16, 1, 0.3, 1] }}>
                <button type="button" className="crypto-slot-btn" onPointerEnter={(e) => e.pointerType === 'mouse' && onFocus(p.pair)} onFocus={() => onFocus(p.pair)} onClick={() => onFocus(p.pair)}
                  aria-label={`Slot ${i + 1}: ${sym}, value ${money(p.value)}, ${pl == null ? 'profit or loss unknown' : `${pl >= 0 ? 'up' : 'down'} ${Math.abs(pl)}% since bought`}`}>
                  <span className="crypto-slot-head">
                    <b className="crypto-slot-sym display-tight">{sym}</b>
                    <span className="crypto-slot-no mono">{pad(i + 1)}</span>
                  </span>
                  <span className="crypto-slot-value">{missing ? <span className="crypto-slot-dash">–</span> : <BigNumber text={money(p.value)} size="md" delay={delay + 0.1} duration={1.1} />}</span>
                  <span className="crypto-slot-pnl">{missing ? <Pill tone="warn">price missing</Pill> : <Delta value={p.pnl_pct} kind="pct" digits={1} arrow />}</span>
                  <span className="crypto-slot-qty mono" title={`Last price ${price(p.last_price)}`}>{qty(p.quantity)} {coinOf(p.pair)}</span>
                  <span className="crypto-slot-pl" aria-hidden="true" style={{ '--pl': pl == null ? 0 : Math.min(1, Math.abs(pl) / 20) }} />
                </button>
              </motion.li>
            )
          })}
        </ol>
      )}
      {(idle || plan) && !off && (
        <motion.dl className="crypto-slots-rule" initial={still ? false : { opacity: 0 }} animate={{ opacity: play ? 1 : 0 }} transition={{ delay: 0.2 + total * 0.06, duration: 0.5 }}>
          <div className="is-up"><dt>▲ Buys</dt><dd>{buyWords}</dd></div>
          <div className="is-down"><dt>▼ Sells</dt><dd>{sellWords}</dd></div>
        </motion.dl>
      )}
    </Tile>
  )
})
