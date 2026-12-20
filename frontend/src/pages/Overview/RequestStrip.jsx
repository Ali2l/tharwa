import { NavLink } from 'react-router-dom'
import { motion } from 'motion/react'
import { Icon } from '../../components'
import { useShellData } from '../../state/ShellData.jsx'
import { useStill } from '../../hooks/ui.jsx'
import { splitRequests, stripText } from '../../data/console.js'

/** A slim strip at the top of the Overview while something needs the owner: how many, the first one, a link. Nothing when nothing is open. */
export function RequestStrip() {
  const { requests } = useShellData()
  const still = useStill()
  const { open, urgent } = splitRequests(requests.data)
  if (!open.length) return null
  return (
    <motion.div className={`ov-strip ${urgent ? 'is-urgent' : ''}`} initial={still ? false : { opacity: 0, y: -12 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.5, ease: [0.16, 1, 0.3, 1] }}>
      <NavLink to="/needs-you" className="ov-strip-link" aria-label={`${stripText(open)}. ${open[0].title}. Open the list.`}>
        <span className="ov-strip-bell" aria-hidden="true">{Icon.needs}</span>
        <span className="ov-strip-text"><b>{stripText(open)}</b><span className="ov-strip-first">{open[0].title}</span></span>
        <span className="ov-strip-go">See {open.length === 1 ? 'it' : 'them'}<svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true"><path d="M3 7h8M7.6 3.6 11 7l-3.4 3.4" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" /></svg></span>
      </NavLink>
    </motion.div>
  )
}
