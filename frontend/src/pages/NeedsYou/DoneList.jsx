import { useId, useState } from 'react'
import { AnimatePresence, motion } from 'motion/react'
import { Tile, TileHeader, Pill, Pager, usePager } from '../../components'
import { useStill } from '../../hooks/ui.jsx'
import { doneVia } from '../../data/console.js'
import { stamp } from '../../utils/figures.js'

const Tick = <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true"><path d="m3 7.4 2.7 2.7L11 4.4" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" /></svg>

/** What was asked before and is finished: collapsed until opened. */
export function DoneList({ rows, loading }) {
  const [open, setOpen] = useState(false)
  const still = useStill()
  const id = useId()
  const pager = usePager('needs-done', rows.length)
  const shown = rows.slice(pager.start, pager.end)
  return (
    <Tile eager order={6} calm label="Done" span={{ base: 12 }} className="needs-donebox">
      <TileHeader kicker="History" title="Done" aside={(
        <>
          <Pill tone="neutral">{loading ? '–' : rows.length}</Pill>
          <button type="button" className="needs-toggle" aria-expanded={open} aria-controls={id} onClick={() => setOpen((o) => !o)}>
            {open ? 'Hide' : 'Show'}
            <svg className="needs-toggle-chev" width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="m2.6 4.4 3.4 3.4 3.4-3.4" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" /></svg>
          </button>
        </>
      )} />
      <AnimatePresence initial={false}>
        {open && (
          <motion.div id={id} className="needs-done-wrap" initial={{ height: 0, opacity: 0 }} animate={{ height: 'auto', opacity: 1 }} exit={{ height: 0, opacity: 0 }} transition={{ duration: still ? 0 : 0.35, ease: [0.16, 1, 0.3, 1] }}>
            <div className="needs-done-in">
              {!rows.length ? <p className="needs-done-none">Nothing done yet.</p> : (
                <>
                  <ul className="needs-done">
                    {shown.map((r) => (
                      <li key={r.id} className={r.status === 'cancelled' ? 'is-cancelled' : ''}>
                        <span className="needs-done-tick">{Tick}</span>
                        <span className="needs-done-title">{r.title}</span>
                        <span className="needs-done-when mono">{r.status === 'cancelled' ? 'Cancelled' : `${stamp(r.done_at)}${doneVia(r.done_via) ? ` · ${doneVia(r.done_via)}` : ''}`}</span>
                      </li>
                    ))}
                  </ul>
                  <Pager pager={pager} label="items" />
                </>
              )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </Tile>
  )
}
