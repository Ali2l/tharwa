import { memo, useState } from 'react'
import { motion } from 'motion/react'
import { Tile, TileHeader, Pill } from '../../components'
import { useInViewOnce, useStill } from '../../hooks/ui.jsx'
import { FOLD_AT, STATE_WORDS, foldable } from '../../data/readiness.js'

const EASE = [0.16, 1, 0.3, 1]
const MARK = {
  done: <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="m3.6 8.4 3 3 5.8-6.6" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" /></svg>,
  not_yet: null,
  attention: <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 3.2v5.6M8 11.9v.1" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" /></svg>,
}
const KICKER = { system: 'Checks on the machine', paper: 'Checks on the record', evidence: 'What the past shows', yours: 'Your to-do list' }

/** A count, drawn as ticks (one per unit) next to the words. It is a tally: it never fills toward a goal colour. */
function Meter({ p, play }) {
  const still = useStill()
  return (
    <div className="rd-meter" role="img" aria-label={p.text}>
      <span className="rd-meter-text mono"><b>{p.have}</b> of {p.need}{p.unit && <em> {p.unit}</em>}</span>
      {p.ticks && (
        <span className="rd-ticks" aria-hidden="true">
          {p.ticks.map((on, i) => <motion.i key={i} className={on ? 'is-on' : ''} initial={still ? false : { scaleY: 0 }} animate={{ scaleY: play ? 1 : 0 }} transition={{ delay: 0.25 + i * 0.02, duration: 0.35, ease: EASE }} />)}
        </span>
      )}
    </div>
  )
}

const Item = memo(function Item({ it, i, play, look, extra }) {
  const still = useStill()
  const [open, setOpen] = useState(false)
  const fold = foldable(it)
  const long = it.detail.length > FOLD_AT
  return (
    <motion.li className={`rd-item is-${it.state}`} initial={still ? false : { opacity: 0, y: 12 }} animate={{ opacity: play ? 1 : 0, y: play ? 0 : 12 }} transition={{ delay: 0.1 + Math.min(i, 8) * 0.06, duration: 0.5, ease: EASE }}>
      <span className="rd-mark" aria-hidden="true">{MARK[it.state]}</span>
      <div className="rd-text">
        <div className="rd-head">
          <h3 className="rd-title">{it.title}</h3>
          {it.state === 'attention' ? <Pill tone="warn" dot>{STATE_WORDS.attention}</Pill> : <span className={`rd-state is-${it.state}`}>{STATE_WORDS[it.state]}</span>}
          {it.manual && <span className={`rd-tag ${look === 'yours' ? 'is-yours' : ''}`}>{look === 'yours' ? 'Yours' : 'Written by hand'}</span>}
        </div>
        <p className={`rd-detail ${fold && !open ? 'is-folded' : ''}`}>{it.detail}</p>
        {extra && <div className="rd-extra"><Pill tone={extra.tag.tone} dot>{extra.tag.label}</Pill><span>{extra.summary}</span></div>}
        {fold && long && <button type="button" className="rd-more" aria-expanded={open} onClick={() => setOpen((o) => !o)}>{open ? 'Show less' : 'Read all'}</button>}
      </div>
      {it.progress && <Meter p={it.progress} play={play} />}
    </motion.li>
  )
})

/** One group of checks as a tile with its own colour. Items that need a look come first and are never shortened. */
export const Group = memo(function Group({ group, order, span, extras }) {
  const [ref, seen] = useInViewOnce('0px')
  return (
    <Tile eager order={order} calm label={group.title} span={span} className={`rd-group rd-look--${group.look}`}>
      <TileHeader kicker={KICKER[group.look]} title={group.title} aside={<span className="rd-count mono">{group.items.length} {group.items.length === 1 ? 'check' : 'checks'}</span>} />
      {group.look === 'yours' && <p className="rd-yours-note">These are yours. The operator changes them when you tell them; nothing here is a button.</p>}
      <ul className="rd-list" ref={ref}>
        {group.items.map((it, i) => <Item key={it.key} it={it} i={i} play={seen} look={group.look} extra={extras?.[it.key]} />)}
      </ul>
    </Tile>
  )
})
