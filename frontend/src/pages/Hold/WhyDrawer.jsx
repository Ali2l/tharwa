import { useRef } from 'react'
import { motion } from 'motion/react'
import { Drawer, Pill, Delta } from '../../components'
import { useStill } from '../../hooks/ui.jsx'
import { dayMonth, money, price } from '../../utils/figures.js'
import { whyModel } from './why.js'

const EASE = [0.16, 1, 0.3, 1]

/** One measure as a bar from 0 to 100 (how much of the group it beat), or just its value when the share is not known. */
function Meter({ m, delay }) {
  const still = useStill()
  return (
    <div className="hold-wm" role="img" aria-label={`${m.label}: ${m.words}`}>
      <div className="hold-wm-top"><span className="label">{m.label}</span>{m.value && <span className="mono hold-wm-val">{m.value}</span>}</div>
      <div className="hold-wm-track" aria-hidden="true">{m.fill != null && <motion.i style={{ width: `${m.fill * 100}%` }} initial={still ? false : { scaleX: 0 }} animate={{ scaleX: 1 }} transition={{ delay, duration: 0.9, ease: EASE }} />}</div>
      <div className="hold-wm-words">{m.words}</div>
    </div>
  )
}

function Moment({ c, delay }) {
  return (
    <section className="hold-wmoment" aria-label={c.title}>
      <h3 className="label hold-wmoment-h">{c.title}{c.when && <span className="mono"> · {/^\d{4}-\d{2}-\d{2}$/.test(c.when) ? dayMonth(c.when) : c.when}</span>}</h3>
      <div className="hold-wmoment-rank">{c.rank == null ? <span className="hold-wmoment-none">Not ranked</span> : <><b className="display-tight">#{c.rank}</b>{c.of && <span> of {c.of}</span>}</>}</div>
      {c.reason && <p className="hold-wmoment-reason">{c.reason}</p>}
      <Meter m={c.quality} delay={delay} />
      <Meter m={c.trend} delay={delay + 0.1} />
    </section>
  )
}

/** Where the stock ranked when it was bought and today, on a strip from 1 to the size of the group, with the buy line and the keep line. */
function Strip({ s }) {
  const still = useStill()
  const pos = (f) => `${(f ?? 0) * 100}%`
  const line = (rank) => (rank && s.total > 1 ? pos((rank - 0.5) / (s.total - 1) - 0.5 / (s.total - 1)) : null)
  return (
    <section className="hold-wstrip" aria-label="Rank then and now">
      <h3 className="label">Its rank, 1 to {s.total}</h3>
      <div className="hold-wstrip-bar">
        {s.buy != null && <span className="hold-wstrip-zone is-buy" style={{ width: line(s.buy) ?? undefined }} />}
        {s.keep != null && s.buy != null && <span className="hold-wstrip-zone is-keep" style={{ left: line(s.buy) ?? undefined, width: `calc(${line(s.keep)} - ${line(s.buy)})` }} />}
        {s.buy != null && <i className="hold-wstrip-line" style={{ left: line(s.buy) }}><em className="mono">{s.buy}</em></i>}
        {s.keep != null && <i className="hold-wstrip-line is-keep" style={{ left: line(s.keep) }}><em className="mono">{s.keep}</em></i>}
        {s.then != null && <motion.b className="hold-wstrip-dot is-then" style={{ left: pos(s.then) }} initial={still ? false : { scale: 0 }} animate={{ scale: 1 }} transition={{ delay: 0.3, type: 'spring', stiffness: 320, damping: 20 }}><span className="sr-only">Bought at rank {s.thenRank}</span></motion.b>}
        {s.now != null && <motion.b className="hold-wstrip-dot is-now" style={{ left: pos(s.now) }} initial={still ? false : { scale: 0 }} animate={{ scale: 1 }} transition={{ delay: 0.45, type: 'spring', stiffness: 320, damping: 20 }}><span className="sr-only">Today at rank {s.nowRank}</span></motion.b>}
      </div>
      <ul className="hold-wstrip-key">
        {s.then != null && <li><i className="is-then" aria-hidden="true" />When bought · #{s.thenRank}</li>}
        {s.now != null && <li><i className="is-now" aria-hidden="true" />Today · #{s.nowRank}</li>}
        <li><i className="is-zone" aria-hidden="true" />Bought: the best {s.buy ?? '–'} · kept to {s.keep ?? '–'}</li>
      </ul>
    </section>
  )
}

/** Why Hold owns a stock: the sentence, its status, then and now side by side, and its rank on a strip. Opens from the table or the map. */
export function WhyDrawer({ position, rule, onClose }) {
  const keep = useRef(position)
  if (position) keep.current = position
  const p = position ?? keep.current
  const m = p ? whyModel(p, rule) : null
  return (
    <Drawer open={Boolean(position)} onClose={onClose} width={640} kicker="Why Hold owns it" title={p?.symbol ?? 'Stock'}>
      {m && (
        <div className="hold-why">
          <p className="display-tight hold-why-lead">{m.sentence}</p>
          <div className="hold-why-tags">
            {m.statusInfo && <Pill tone={m.statusInfo.tone} dot>{m.statusInfo.label}</Pill>}
            {!m.hasWhy && <Pill tone="neutral">Only today’s figures are known</Pill>}
          </div>
          <div className="hold-why-owned mono">
            <span>Value <b>{money(p.value, 0)}</b></span>
            <span>Bought at <b>{price(p.avg_cost)}</b></span>
            <span><Delta value={p.pnl_pct} kind="pct" digits={1} arrow /> since bought</span>
          </div>
          <div className={`hold-why-moments ${m.then ? 'has-both' : ''}`}>
            {m.then && <Moment c={m.then} delay={0.25} />}
            <Moment c={m.now} delay={0.4} />
          </div>
          {m.strip && <Strip s={m.strip} />}
          {m.flags.length > 0 && <ul className="hold-why-flags" aria-label="Notes">{m.flags.map((f) => <li key={f}>{f}</li>)}</ul>}
        </div>
      )}
    </Drawer>
  )
}
