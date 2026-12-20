import { animate, motion, useMotionValue, useMotionValueEvent } from 'motion/react'
import { arc } from 'd3-shape'
import { useEffect, useId, useState } from 'react'
import { useStill } from '../hooks/ui.jsx'
import { STRATEGY_LABEL, strategyTone } from '../design/tokens.js'
import { money, num } from '../utils/figures.js'
import { finiteNumber } from '../utils/format.js'
import './Ring.css'

/**
 * Ring: the allocation donut. Outer ring = each segment's share; inner ring = invested (bright) vs cash (hatched).
 * Props: segments [{ key: 'hold'|'hunt'|'crypto', value, share (0-100), cash }]; centre {value, label} shown when
 * nothing is hovered (hovering or focusing a segment shows that segment); size; active/onActive for linked highlighting.
 */
export function Ring({ segments, centre, size = 236, active, onActive, delay = 0.55 }) {
  const still = useStill()
  const uid = useId().replace(/:/g, '')
  const [local, setLocal] = useState(null)
  const cur = active !== undefined ? active : local
  const set = (k) => { setLocal(k); onActive?.(k) }
  const pv = useMotionValue(still ? 1 : 0)
  const [p, setP] = useState(still ? 1 : 0)
  useMotionValueEvent(pv, 'change', setP)
  useEffect(() => {
    if (still) { pv.set(1); return }
    const c = animate(pv, 1, { delay, duration: 1.6, ease: [0.65, 0, 0.35, 1] })
    return () => c.stop()
  }, [still, pv, delay])

  const c = size / 2, rOut = size * 0.44, thick = size * 0.1, rIn = rOut - thick - 9, pad = 0.035
  const sweep = p * Math.PI * 2
  let a = 0
  // a segment without a usable share (price missing) is left out of the ring, never drawn as NaN
  const segs = segments.filter((s) => finiteNumber(s.share) != null && s.share > 0).map((s) => { const span = (s.share / 100) * Math.PI * 2; const r = { s, a0: a, a1: a + span, t: strategyTone(s.key) }; a += span; return r })
  const gen = arc().cornerRadius(5)
  const clip = (a0, a1) => ({ startAngle: a0, endAngle: Math.max(a0, Math.min(a1, sweep)) })
  const activeSeg = segs.find((x) => x.s.key === cur)
  return (
    <div className="ring" style={{ width: size, height: size, '--ring': `${size}px` }} onPointerLeave={() => set(null)}>
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} style={{ overflow: 'visible' }} role="img" aria-label="Share of money in each strategy">
        <defs>
          {segs.map(({ s }) => <filter key={s.key} id={`${uid}-g-${s.key}`} x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation="7" /></filter>)}
          <linearGradient id={`${uid}-orbit`} x1="0" x2="1"><stop offset="0" stopColor="#fff" stopOpacity="0" /><stop offset="1" stopColor="#fff" stopOpacity="0.95" /></linearGradient>
          <pattern id={`${uid}-hatch`} width="4" height="4" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><line x1="0" y1="0" x2="0" y2="4" stroke="rgb(255 255 255 / 0.35)" strokeWidth="1.3" /></pattern>
        </defs>
        <g transform={`translate(${c},${c})`}>
          <circle r={rOut - thick / 2} fill="none" stroke="rgb(255 255 255 / 0.05)" strokeWidth={thick} />
          {segs.map(({ s, a0, a1, t }) => (
            <path key={`g${s.key}`} d={gen({ ...clip(a0 + pad, a1 - pad), innerRadius: rOut - thick, outerRadius: rOut }) ?? ''} fill={t.color}
              opacity={cur && cur !== s.key ? 0.12 : 0.55} filter={`url(#${uid}-g-${s.key})`} />
          ))}
          {segs.map(({ s, a0, a1, t }) => {
            const on = cur === s.key
            return (
              <path key={s.key} className="ring-seg" tabIndex={0}
                d={gen({ ...clip(a0 + pad, a1 - pad), innerRadius: rOut - thick - (on ? 2 : 0), outerRadius: rOut + (on ? 6 : 0) }) ?? ''}
                fill={t.color} opacity={cur && !on ? 0.35 : 1}
                aria-label={`${STRATEGY_LABEL[s.key]}: ${num(s.share, 1)}% of total, ${money(s.value)}`}
                onPointerEnter={() => set(s.key)} onFocus={() => set(s.key)} onBlur={() => set(null)} />
            )
          })}
          {segs.map(({ s, a0, a1, t }) => {
            const span = a1 - a0 - pad * 2
            const invested = finiteNumber(s.cash) != null && finiteNumber(s.value) > 0 ? Math.max(0, Math.min(1, (s.value - s.cash) / s.value)) : 1
            const mid = a0 + pad + span * invested
            const d1 = gen({ ...clip(a0 + pad, mid), innerRadius: rIn - 5, outerRadius: rIn }) ?? ''
            const d2 = gen({ ...clip(mid, a1 - pad), innerRadius: rIn - 5, outerRadius: rIn }) ?? ''
            return (
              <g key={`in${s.key}`} opacity={cur && cur !== s.key ? 0.3 : 1} style={{ transition: 'opacity .25s' }}>
                <path d={d1} fill={t.ink} opacity={0.9} />
                <path d={d2} fill={`url(#${uid}-hatch)`} /><path d={d2} fill={t.color} opacity={0.15} />
              </g>
            )
          })}
          {!still && (
            <g className="ring-orbit" opacity={p >= 1 ? 1 : 0} style={{ transition: 'opacity .8s' }}>
              <path d={arc()({ startAngle: 0, endAngle: 0.9, innerRadius: rOut + 9, outerRadius: rOut + 10.5 }) ?? ''} fill={`url(#${uid}-orbit)`} />
              <circle cx={(rOut + 9.75) * Math.sin(0.9)} cy={-(rOut + 9.75) * Math.cos(0.9)} r="2.4" fill="#fff" style={{ filter: 'drop-shadow(0 0 6px #fff)' }} />
            </g>
          )}
        </g>
      </svg>
      <div className="ring-centre">
        {activeSeg ? (
          <motion.div key={activeSeg.s.key} initial={still ? false : { opacity: 0, scale: 0.9 }} animate={{ opacity: 1, scale: 1 }}>
            <div className="display ring-big" style={{ color: activeSeg.t.ink }}>{num(activeSeg.s.share, 1)}%</div>
            <div className="ring-sub">{STRATEGY_LABEL[activeSeg.s.key]}</div>
            <div className="ring-sub2 mono">{money(activeSeg.s.value)}</div>
          </motion.div>
        ) : (
          <div>
            <div className="display ring-big">{centre?.value}</div>
            <div className="label">{centre?.label}</div>
          </div>
        )}
      </div>
    </div>
  )
}
