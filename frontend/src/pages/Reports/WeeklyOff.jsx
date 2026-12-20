import { memo } from 'react'
import { motion } from 'motion/react'
import { NavLink } from 'react-router-dom'
import { Tile, TileHeader, StatePill } from '../../components'
import { useStill } from '../../hooks/ui.jsx'

const EASE = [0.16, 1, 0.3, 1]

/**
 * The weekly part while there is no weekly report. Hunting writes it (biggest moves, its ideas, the AI judge), so with Hunting
 * switched off this is one deliberate state instead of empty tallies: Hunting's sight mark, dimmed, and the reason in plain words.
 * `state` is 'off' | 'paused' | 'active' (the page's Hunting state, the whole-bot pause already folded in).
 */
export const WeeklyOff = memo(function WeeklyOff({ state }) {
  const still = useStill()
  const off = state === 'off'
  const label = off ? 'Hunting off' : state === 'paused' ? 'Hunting paused' : 'Hunting active'
  return (
    <Tile eager order={1} strategy="hunt" label="Weekly report" className={`rp-off ${off ? 'is-off' : ''}`}>
      <TileHeader kicker="Weekly report" title={off ? 'Hunting is off' : 'No weekly report yet'} aside={off ? null : <StatePill state={state ?? 'waiting'} label={label} />} />
      <div className="rp-off-body">
        <svg className="rp-off-mark" width="148" height="148" viewBox="0 0 148 148" aria-hidden="true">
          <motion.circle cx="74" cy="74" r="66" className="rp-off-ring" fill="none" initial={still ? false : { pathLength: 0, opacity: 0 }} animate={{ pathLength: 1, opacity: 1 }} transition={{ delay: 0.3, duration: 1.4, ease: [0.65, 0, 0.35, 1] }} />
          <circle cx="74" cy="74" r="52" className="rp-off-dash" fill="none" />
          <motion.g initial={still ? false : { opacity: 0, scale: 0.85 }} animate={{ opacity: 1, scale: 1 }} transition={{ delay: 0.6, duration: 0.7, ease: EASE }} style={{ transformOrigin: '74px 74px' }}>
            <circle cx="74" cy="74" r="26" className="rp-off-sight" fill="none" />
            <circle cx="74" cy="74" r="8" className="rp-off-sight" fill="none" />
            <path d="M74 30v14M74 104v14M30 74h14M104 74h14" className="rp-off-sight" />
            {off && <path d="M50 98 98 50" className="rp-off-slash" />}
          </motion.g>
        </svg>
        <p className="rp-off-line">{off ? 'No weekly report while it is off' : 'The first one is still to come'}</p>
        <NavLink to="/hunt" className="rp-off-link">Open Hunting <span aria-hidden="true">{'→'}</span></NavLink>
      </div>
    </Tile>
  )
})
