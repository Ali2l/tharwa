import { memo } from 'react'
import { motion } from 'motion/react'
import { Tile, TileHeader, EmptyState, Skeleton } from '../../components'
import { useInViewOnce, useNow, useStill } from '../../hooks/ui.jsx'
import { STRATEGY_VARS } from '../../design/tokens.js'
import { TAGS } from '../../data/console.js'
import { countdown, relDay } from '../../utils/figures.js'
import { parseDate } from '../../utils/format.js'

/** The time left, ticking. A leaf: only this re-renders every second. */
function Left({ at }) {
  const now = useNow()
  const t = parseDate(at)
  if (!t) return <span className="mono">–</span>
  const ms = t.getTime() - now.getTime()
  return <span className="mono">{ms <= 0 ? 'now' : `in ${countdown(ms, false)}`}</span>
}

/** The jobs the bot will run next, with a countdown to each. */
export const Upcoming = memo(function Upcoming({ items, loading }) {
  const still = useStill()
  const now = useNow()
  const [ref, seen] = useInViewOnce('0px')
  const list = Array.isArray(items) ? items : []
  return (
    <Tile eager order={6} calm label="Coming up" className="today-up">
      <TileHeader kicker="Next jobs" title="Coming up" />
      <div ref={ref}>
        {loading ? <div className="today-up-skel">{[0, 1, 2].map((i) => <Skeleton key={i} height={58} radius={14} />)}</div>
          : !list.length ? <EmptyState compact title="Nothing is scheduled" />
          : (
            <ol className="today-up-list">
              {list.map((j, i) => {
                const tag = TAGS[j.strategy]
                return (
                  <motion.li key={`${j.job}|${j.at}`} className={`today-up-row ${i === 0 ? 'is-next' : ''}`} style={tag ? STRATEGY_VARS[tag.key] : undefined}
                    initial={still ? false : { opacity: 0, y: 10 }} animate={{ opacity: seen ? 1 : 0, y: seen ? 0 : 10 }} transition={{ delay: 0.15 + i * 0.07, duration: 0.45, ease: [0.16, 1, 0.3, 1] }}>
                    <i className="today-up-dot" aria-hidden="true" />
                    <div className="today-up-text">
                      <span className="today-up-title">{j.title}</span>
                      <span className="today-up-at mono">{relDay(j.at, now)}</span>
                    </div>
                    <span className="today-up-left"><Left at={j.at} /></span>
                  </motion.li>
                )
              })}
            </ol>
          )}
      </div>
    </Tile>
  )
})
