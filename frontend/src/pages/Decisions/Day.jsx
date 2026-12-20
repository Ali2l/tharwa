import { memo } from 'react'
import { motion } from 'motion/react'
import { Tile } from '../../components'
import { useInViewOnce, useStill } from '../../hooks/ui.jsx'
import { dayHeading } from '../../data/console.js'
import { plainWords } from '../../data/derive.js'
import { hhmm } from '../../utils/figures.js'

const AREA = { hold: 'Hold', hunting: 'Hunting', crypto: 'Crypto', system: 'System', money: 'Money' }
const EASE = [0.16, 1, 0.3, 1]
const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

const Chart = <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true"><path d="M2 12V6.5M6 12V2.5M10 12V8M12.6 12H1.4" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>

const Card = memo(function Card({ r, i, play }) {
  const still = useStill()
  const evidence = r.evidence?.trim()
  return (
    <motion.li className={`dec-card dec-area--${r.area}`} initial={still ? false : { opacity: 0, y: 18 }} animate={{ opacity: play ? 1 : 0, y: play ? 0 : 18 }} transition={{ delay: 0.1 + i * 0.07, duration: 0.55, ease: EASE }}>
      <Tile eager calm label={r.title} className="dec-tile">
        <div className="dec-card-top">
          <span className="dec-tag"><i aria-hidden="true" />{AREA[r.area] ?? plainWords(r.area)}</span>
          <time className="dec-time mono" dateTime={r.at}>{hhmm(r.at)}</time>
          {r.author && r.author !== 'operator' && <span className="dec-author">{r.author}</span>}
        </div>
        <h3 className="display-tight dec-title">{plainWords(r.title)}</h3>
        <div className="dec-cols">
          <section className="dec-col"><h4 className="label">What changed</h4><p>{plainWords(r.what)}</p></section>
          <section className="dec-col"><h4 className="label">Why</h4><p>{plainWords(r.why)}</p></section>
        </div>
        {evidence && <aside className="dec-evidence"><span className="dec-evidence-mark">{Chart}</span><div><h4 className="label">Evidence</h4><p>{plainWords(evidence)}</p></div></aside>}
      </Tile>
    </motion.li>
  )
})

/** One day of decisions: a sticky day mark on the left, the cards on the right. */
export const Day = memo(function Day({ date, items, today }) {
  const [ref, seen] = useInViewOnce('0px 0px -4% 0px')
  const [y, m, d] = date.split('-').map(Number)
  const head = dayHeading(date, today)
  return (
    <section className="dec-day" ref={ref} aria-label={head === 'Today' || head === 'Yesterday' ? `${head}, ${d} ${MON[m - 1]}` : head}>
      <header className="dec-day-head">
        <div className="dec-day-mark">
          <span className="display dec-day-n">{Number.isFinite(d) ? d : '–'}</span>
          <span className="dec-day-m">{MON[m - 1] ?? ''} {Number.isFinite(y) ? y : ''}</span>
          {(head === 'Today' || head === 'Yesterday') && <span className="label dec-day-rel">{head}</span>}
          <span className="dec-day-count mono">{items.length} {items.length === 1 ? 'decision' : 'decisions'}</span>
        </div>
      </header>
      <ol className="dec-list">{items.map((r, i) => <Card key={r.id} r={r} i={i} play={seen} />)}</ol>
    </section>
  )
})
