import { memo } from 'react'
import { motion } from 'motion/react'
import { NavLink } from 'react-router-dom'
import { Tile, TileHeader, Delta } from '../../components'
import { useStill } from '../../hooks/ui.jsx'
import { plainWords } from '../../data/derive.js'
import { fromFraction } from './derive.js'
import { Fig } from './Fig.jsx'

const EASE = [0.16, 1, 0.3, 1]

function IdeaList({ items, kind, delay }) {
  const still = useStill()
  if (!items.length) return <div className="rp-idea-none">None</div>
  return (
    <ul className="rp-idea-list">
      {items.map((t, i) => (
        <motion.li key={`${t.id ?? i}`} initial={still ? false : { opacity: 0, x: 10 }} animate={{ opacity: 1, x: 0 }} transition={{ delay: delay + i * 0.07, duration: 0.45, ease: EASE }}>
          {t.id != null ? (
            <NavLink to={`/hunt/${encodeURIComponent(t.id)}`} className={`rp-idea rp-idea--${kind}`}>
              <span className="rp-idea-title">{plainWords(t.title ?? 'Untitled idea')}</span>
              {kind === 'closed' ? <Delta value={fromFraction(t.return)} kind="pct" digits={1} size="lg" arrow /> : <span className="rp-idea-go" aria-hidden="true">{'→'}</span>}
            </NavLink>
          ) : (
            <div className={`rp-idea rp-idea--${kind}`}><span className="rp-idea-title">{plainWords(t.title ?? 'Untitled idea')}</span></div>
          )}
        </motion.li>
      ))}
    </ul>
  )
}

/** The ideas Hunting opened and closed during the report's week; a closed idea shows its final return. */
export const Ideas = memo(function Ideas({ week }) {
  const opened = Array.isArray(week?.opened) ? week.opened : []
  const closed = Array.isArray(week?.closed) ? week.closed : []
  const n = (list) => (week ? String(list.length) : '–')
  return (
    <Tile eager order={3} strategy="hunt" label="Ideas this week" className="rp-ideas">
      <TileHeader kicker="Hunting" title="Ideas this week" />
      <div className="rp-ideas-figs">
        <div className="rp-ifig"><Fig text={n(opened)} size="lg" delay={0.6} /><span className="label">Opened</span></div>
        <div className="rp-ifig"><Fig text={n(closed)} size="lg" delay={0.7} /><span className="label">Closed</span></div>
      </div>
      {week ? (
        <div className="rp-ideas-body">
          <div className="label rp-sub">Opened</div>
          <IdeaList items={opened} kind="opened" delay={0.7} />
          <div className="label rp-sub">Closed</div>
          <IdeaList items={closed} kind="closed" delay={0.85} />
        </div>
      ) : <div className="rp-idea-none">No weekly report yet</div>}
    </Tile>
  )
})
