import { memo } from 'react'
import { motion } from 'motion/react'
import { Tile, TileHeader, Ring, BigNumber, StrategyBadge, Pill, StatePill } from '../../components'
import { useStill } from '../../hooks/ui.jsx'
import { STRATEGY_VARS } from '../../design/tokens.js'
import { percentOf } from '../../data/derive.js'
import { finiteNumber } from '../../utils/format.js'
import { money, num } from '../../utils/figures.js'

/** Allocation: the ring plus one row per strategy (value, share, cash). Hover links to the rest of the page. A strategy with no price yet shows "–" and a pill;
    one switched off in the settings (`offKeys`, comma-separated) carries the Off pill, so its cash reads as parked, not idle by mistake. */
export const Allocation = memo(function Allocation({ overview, active, onActive, offKeys = '' }) {
  const still = useStill()
  const sleeves = overview.sleeves ?? []
  const segs = sleeves.map((s) => ({ key: s.name, value: s.value, share: s.share_pct, cash: s.cash }))
  const known = sleeves.filter((s) => finiteNumber(s.value) != null)
  const cash = known.reduce((a, s) => a + (finiteNumber(s.cash) ?? 0), 0)
  const sum = known.reduce((a, s) => a + s.value, 0)
  const investedPct = sum > 0 ? Math.round(((sum - cash) / sum) * 100) : null
  return (
    <Tile eager order={1} label="Allocation" spot="227 91 255" span={{ base: 12, xl: 4 }} className="ov-alloc">
      <TileHeader kicker="Allocation" title="Where the money sits" aside={<span className="mono ov-alloc-total">{money(overview.total?.value)}</span>} />
      <div className="ov-alloc-body">
        <Ring size={176} segments={segs} centre={{ value: investedPct == null ? '–' : `${investedPct}%`, label: 'invested' }} active={active} onActive={onActive} />
        <ul className="ov-alloc-list">
          {sleeves.map((s, i) => {
            const cashPct = percentOf(s.cash, s.value)
            const missing = finiteNumber(s.value) == null
            return (
              <motion.li key={s.name} className={`ov-alloc-row ${active === s.name ? 'is-on' : ''}`} style={STRATEGY_VARS[s.name]}
                onPointerEnter={() => onActive(s.name)} onPointerLeave={() => onActive(null)}
                initial={still ? false : { opacity: 0, x: 12 }} animate={{ opacity: 1, x: 0 }} transition={{ delay: 0.9 + i * 0.1, duration: 0.5 }}>
                <div className="ov-alloc-line"><span className="ov-alloc-id"><StrategyBadge strategy={s.name} />{offKeys.split(',').includes(s.name) && <StatePill state="off" />}</span><span className="mono ov-alloc-share">{missing ? <Pill tone="warn">price missing</Pill> : `${num(s.share_pct, 1)}%`}</span></div>
                <BigNumber text={money(s.value)} size="md" delay={0.9 + i * 0.1} />
                {cashPct != null ? (
                  <>
                    <div className="ov-alloc-bar" title={`${Math.round(cashPct)}% cash`}><span style={{ width: `${100 - cashPct}%` }} /><span className="is-cash" style={{ width: `${cashPct}%` }} /></div>
                    <div className="ov-alloc-cash mono">{Math.round(cashPct)}% cash</div>
                  </>
                ) : <div className="ov-alloc-cash mono">cash –</div>}
              </motion.li>
            )
          })}
        </ul>
      </div>
    </Tile>
  )
})
