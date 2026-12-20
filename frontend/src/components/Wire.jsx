import { motion } from 'motion/react'
import { STRATEGY_LABEL, STRATEGY_VARS } from '../design/tokens.js'
import { useStill } from '../hooks/ui.jsx'
import { hhmm, relDay } from '../utils/figures.js'
import { ago, plainWords } from '../data/derive.js'
import './Wire.css'

const KIND_GLYPH = { daily_run: '↻', rebalance: '⇄', opened: '↗', closed: '✓', rejected: '✕', triggered: '⚡', paused: '‖', resumed: '▶', launch: '★' }

/** Wire: the activity feed as a wire service. One plain sentence per row, mono timestamp, strategy tag.
    Props: items [{ id, at (Date), strategy: 'hold'|'hunt'|'crypto'|'bot'|'you', kind?, text, detail?, tone?:'warn' }];
    now (Date, for "Today/Yesterday" and the "45m ago" column); limit; play. Text always passes through plainWords(), so API wording
    ("sleeve", "thesis") never reaches the screen. Feed it with toWireItems(api activity) from data/derive.js. */
export function Wire({ items, now, limit, play = true }) {
  const still = useStill()
  const list = limit ? items.slice(0, limit) : items
  return (
    <ol className="wire">
      {list.map((a, i) => {
        const strat = STRATEGY_LABEL[a.strategy]
        return (
          <motion.li key={a.id} className={`wire-row ${a.tone === 'warn' ? 'is-warn' : ''}`} style={STRATEGY_VARS[a.strategy]}
            initial={still ? false : { opacity: 0, x: -14 }} animate={{ opacity: play ? 1 : 0, x: play ? 0 : -14 }} transition={{ delay: 0.15 + i * 0.07, duration: 0.5, ease: [0.16, 1, 0.3, 1] }}>
            <span className="wire-time mono">{now ? relDay(a.at, now) : hhmm(a.at)}</span>
            <span className="wire-glyph" aria-hidden="true">{KIND_GLYPH[a.kind] ?? '•'}</span>
            <span className="wire-tag">{strat ?? (a.strategy === 'you' ? 'You' : 'Bot')}</span>
            <span className="wire-text">{plainWords(a.text)}{a.detail && <em className="wire-detail mono">{a.detail}</em>}</span>
            {now && <span className="wire-ago mono">{ago(a.at, now)}</span>}
          </motion.li>
        )
      })}
    </ol>
  )
}
