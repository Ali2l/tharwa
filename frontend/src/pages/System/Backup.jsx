import { memo } from 'react'
import { motion } from 'motion/react'
import { Tile, Pill, Skeleton } from '../../components'
import { useNow, useStill } from '../../hooks/ui.jsx'
import { backupStatus } from '../../data/console.js'

const KEEP = 30 // the bot keeps the newest 30 daily copies

const Shield = (
  <svg width="22" height="22" viewBox="0 0 22 22" aria-hidden="true"><path d="M11 2.2 18 5v5.4c0 4.2-2.8 7.6-7 9.4-4.2-1.8-7-5.2-7-9.4V5z" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round" /><path d="m7.6 11 2.4 2.4 4.4-4.8" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" /></svg>
)

/** One line about backups: when the last one was saved and how many are kept. Warns when there is none or the newest is older than two days. */
export const Backup = memo(function Backup({ v2system }) {
  const now = useNow()
  const still = useStill()
  const b = v2system.data?.backup
  const unknown = !b
  const st = backupStatus(b ?? null, now)
  const kept = Math.max(0, Math.min(KEEP, Number(b?.count) || 0))
  return (
    <Tile eager order={2} calm label="Backups" span={{ base: 12 }} className={`sys-backup ${st.tone === 'warn' ? 'is-warn' : 'is-ok'}`} id="sys-backup">
      {!v2system.data && !v2system.error ? <Skeleton height={56} radius={16} /> : (
        <div className="sys-backup-row">
          <span className="sys-backup-mark">{Shield}</span>
          <div className="sys-backup-text">
            <div className="label sys-backup-kicker">Backups</div>
            <div className="display-tight sys-backup-head" role="status">{unknown ? 'Backup status unknown' : st.head}</div>
            {(st.sub || v2system.error) && <div className="sys-backup-sub">{st.sub || 'The backup line could not load.'}</div>}
          </div>
          {!unknown && (
            <div className="sys-backup-side">
              <ul className="sys-backup-ticks" aria-hidden="true">
                {Array.from({ length: KEEP }, (_, i) => (
                  <motion.li key={i} className={i < kept ? 'is-on' : ''} initial={still ? false : { scaleY: 0 }} animate={{ scaleY: 1 }} transition={{ delay: 0.4 + i * 0.018, duration: 0.4, ease: [0.16, 1, 0.3, 1] }} />
                ))}
              </ul>
              <div className="sys-backup-pills">
                <Pill tone={st.tone === 'ok' ? 'up' : 'warn'} dot>{kept} of {KEEP} kept</Pill>
                {st.where && <Pill tone="neutral">{st.where}</Pill>}
              </div>
            </div>
          )}
        </div>
      )}
    </Tile>
  )
})
