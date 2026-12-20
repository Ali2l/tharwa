import { memo, useState } from 'react'
import { AnimatePresence, motion } from 'motion/react'
import { Tile, TileHeader, Pill, EmptyState, Skeleton } from '../../components'
import { useInViewOnce, useStill } from '../../hooks/ui.jsx'
import { checksModel } from '../../data/console.js'

const EASE = [0.16, 1, 0.3, 1]
const MARK = {
  true: <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="m3.6 8.4 3 3 5.8-6.6" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" /></svg>,
  false: <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="M4.4 4.4l7.2 7.2M11.6 4.4l-7.2 7.2" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" /></svg>,
  null: <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="M4.6 8h6.8" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" /></svg>,
}
const WORD = { true: 'Passed', false: 'Needs attention', null: 'Did not apply' }

/** A check that failed: big, red, its sentence always shown. Impossible to miss. */
const Failed = memo(function Failed({ c, i, play }) {
  const still = useStill()
  return (
    <motion.li className="today-chk-bad" initial={still ? false : { opacity: 0, y: 12 }} animate={{ opacity: play ? 1 : 0, y: play ? 0 : 12 }} transition={{ delay: 0.15 + i * 0.08, duration: 0.5, ease: EASE }}>
      <span className="today-chk-mark" aria-hidden="true">{MARK.false}</span>
      <div className="today-chk-bad-text">
        <span className="label today-chk-bad-kicker">Needs attention</span>
        <span className="today-chk-title">{c.title}</span>
        {c.detail && <span className="today-chk-detail">{c.detail}</span>}
      </div>
    </motion.li>
  )
})

/** A passed or not-applicable check: one small mark with its title; its sentence opens on click and shows on hover as a tooltip. */
const Quiet = memo(function Quiet({ c, i, play, open, onToggle }) {
  const still = useStill()
  const state = String(c.ok)
  return (
    <motion.li className={`today-chk-ok is-${c.ok === null ? 'na' : 'pass'} ${open ? 'is-open' : ''}`} initial={still ? false : { opacity: 0, scale: 0.94 }} animate={{ opacity: play ? 1 : 0, scale: play ? 1 : 0.94 }} transition={{ delay: 0.2 + i * 0.05, duration: 0.45, ease: EASE }}>
      <button type="button" className="today-chk-btn" aria-expanded={open} title={c.detail || undefined} onClick={onToggle}>
        <span className="today-chk-mark" aria-hidden="true">{MARK[state]}</span>
        <span className="today-chk-title">{c.title}</span>
        <span className="sr-only">{WORD[state]}</span>
      </button>
      <AnimatePresence initial={false}>
        {open && c.detail && (
          <motion.p className="today-chk-more" initial={{ height: 0, opacity: 0 }} animate={{ height: 'auto', opacity: 1 }} exit={{ height: 0, opacity: 0 }} transition={{ duration: still ? 0 : 0.28, ease: EASE }}>
            <span>{c.detail}</span>
          </motion.p>
        )}
      </AnimatePresence>
    </motion.li>
  )
})

/** The morning checks for the day: a one-line summary, failed checks first and loud, the rest as a quiet grid of marks. */
export const DailyChecks = memo(function DailyChecks({ checks, loading, error }) {
  const [ref, seen] = useInViewOnce('0px')
  const [open, setOpen] = useState(null)
  const m = checksModel(checks)
  const bad = m.tone === 'bad'
  return (
    <Tile eager order={5} calm label="Daily checks" span={{ base: 12 }} className={`today-chk ${bad ? 'has-bad' : m.tone === 'good' ? 'is-good' : ''}`}>
      <TileHeader kicker="Written each morning" title="Daily checks" aside={!loading && !error && m.state === 'ready' ? (
        <Pill tone={bad ? 'down' : m.tone === 'good' ? 'up' : 'neutral'} dot live={bad}>{m.summary}</Pill>
      ) : null} />
      <div ref={ref} className="today-chk-body">
        {loading ? <div className="today-chk-skel"><Skeleton height={44} radius={14} /><Skeleton height={44} radius={14} /><Skeleton height={44} radius={14} /></div>
          : error ? <EmptyState compact tone="error" title="The checks could not load" detail={error.message} />
          : m.state === 'none' ? <p className="today-chk-none">Checks are written each morning for the day before.</p>
          : (
            <>
              {bad && <ul className="today-chk-badlist" aria-label="Checks that need attention">{m.failed.map((c, i) => <Failed key={c.key} c={c} i={i} play={seen} />)}</ul>}
              <ul className="today-chk-grid" aria-label={bad ? 'The other checks' : 'Checks'}>
                {[...m.passed, ...m.skipped].map((c, i) => <Quiet key={c.key} c={c} i={i} play={seen} open={open === c.key} onToggle={() => setOpen((o) => (o === c.key ? null : c.key))} />)}
              </ul>
            </>
          )}
      </div>
    </Tile>
  )
})
