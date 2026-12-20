import { memo, useState } from 'react'
import { AnimatePresence, motion } from 'motion/react'
import { Tile, TileHeader, Pill, EmptyState, Skeleton } from '../../components'
import { useInViewOnce, useStill } from '../../hooks/ui.jsx'
import { STRATEGY_VARS } from '../../design/tokens.js'
import { timelineItems } from '../../data/console.js'
import { hhmm } from '../../utils/figures.js'
import { GLYPH } from './glyphs.jsx'

const EASE = [0.16, 1, 0.3, 1]
const SHOWN = 14 // a busy day opens with this many; the rest sit behind one button

function Tag({ tag }) {
  if (!tag) return null
  const own = STRATEGY_VARS[tag.key]
  return <span className={`today-tag ${own ? '' : `is-${tag.key}`}`} style={own}><i aria-hidden="true" />{tag.label}</span>
}

const Event = memo(function Event({ it, i, play, open, onToggle }) {
  const still = useStill()
  const { parts } = it
  return (
    <motion.li className={`today-ev is-${it.tone} is-${it.kind}`} initial={still ? false : { opacity: 0, x: -14 }} animate={{ opacity: play ? 1 : 0, x: play ? 0 : -14 }}
      transition={{ delay: 0.1 + Math.min(i, 12) * 0.06, duration: 0.5, ease: EASE }}>
      <time className="today-ev-time mono" dateTime={it.at.toISOString()}>{hhmm(it.at)}</time>
      <span className="today-ev-node" aria-hidden="true">{GLYPH[it.glyph]}</span>
      <div className={`today-ev-card ${it.expandable ? 'is-click' : ''} ${open ? 'is-open' : ''}`}>
        <div className="today-ev-meta"><span className="label today-ev-kind">{it.kindLabel}</span><Tag tag={it.tag} /></div>
        {it.expandable ? (
          <button type="button" className="today-ev-title today-ev-toggle" aria-expanded={open} onClick={onToggle}>
            <span>{it.title}</span>
            <svg className="today-ev-chev" width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="m2.6 4.4 3.4 3.4 3.4-3.4" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" /></svg>
          </button>
        ) : <div className="today-ev-title">{it.title}</div>}
        <AnimatePresence initial={false}>
          {open && (
            <motion.div className="today-ev-detail" initial={{ height: 0, opacity: 0 }} animate={{ height: 'auto', opacity: 1 }} exit={{ height: 0, opacity: 0 }} transition={{ duration: still ? 0 : 0.32, ease: EASE }}>
              <div className="today-ev-detail-in">
                {parts.lead && <p>{parts.lead}</p>}
                {parts.why && <p><b className="label">Why</b>{parts.why}</p>}
                {parts.evidence && <p><b className="label">Evidence</b>{parts.evidence}</p>}
              </div>
            </motion.div>
          )}
        </AnimatePresence>
      </div>
    </motion.li>
  )
})

/** The day as a rail of events, newest first: local time, a picture and colour per kind and severity, the strategy as a tag, details that open. */
export const DayTimeline = memo(function DayTimeline({ items, loading, error, onRetry }) {
  const [ref, seen] = useInViewOnce('0px')
  const [openId, setOpenId] = useState(null)
  const [all, setAll] = useState(false)
  const rows = timelineItems(items)
  const shown = all ? rows : rows.slice(0, SHOWN)
  return (
    <Tile eager order={5} calm label="Timeline" span={{ base: 12, xl: 8 }} className="today-tl-tile">
      <TileHeader kicker="Newest first" title="What happened" aside={!loading && !error ? <Pill tone="neutral">{rows.length} {rows.length === 1 ? 'event' : 'events'}</Pill> : null} />
      <div ref={ref} className="today-tl-wrap">
        {loading ? <div className="today-tl-skel">{[0, 1, 2, 3].map((i) => <Skeleton key={i} height={64} radius={16} />)}</div>
          : error ? <EmptyState compact tone="error" title="The timeline could not load" detail={error.message} action={{ label: 'Try again', onClick: onRetry }} />
          : !rows.length ? <EmptyState title="Nothing happened today." detail="Markets were closed or no rule fired." />
          : (
            <>
              <ol className="today-tl">
                {shown.map((it, i) => <Event key={it.id} it={it} i={i} play={seen} open={openId === it.id} onToggle={() => setOpenId((o) => (o === it.id ? null : it.id))} />)}
              </ol>
              {rows.length > SHOWN && <button type="button" className="today-more" onClick={() => setAll((v) => !v)}>{all ? 'Show fewer' : `Show ${rows.length - SHOWN} more`}</button>}
            </>
          )}
      </div>
    </Tile>
  )
})
