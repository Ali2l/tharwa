import { memo } from 'react'
import { motion } from 'motion/react'
import { Tile, TileHeader } from '../../components'
import { useInViewOnce, useStill } from '../../hooks/ui.jsx'
import { howPicks } from './why.js'

/** "How Hold picks", written from the bot's own rule: nothing on this card is fixed text about the numbers. Hidden when the bot sent no rule. */
export const HowPicks = memo(function HowPicks({ rule }) {
  const still = useStill()
  const [ref, seen] = useInViewOnce('0px')
  const steps = howPicks(rule)
  if (!steps) return null
  return (
    <Tile order={5} strategy="hold" calm label="How Hold picks" span={{ base: 12 }} className="hold-how" id="hold-how">
      <TileHeader kicker="The rule" title="How Hold picks" />
      <ol className="hold-how-steps" ref={ref}>
        {steps.map((s, i) => (
          <motion.li key={s.key} className="hold-how-step" initial={still ? false : { opacity: 0, y: 12 }} animate={{ opacity: seen ? 1 : 0, y: seen ? 0 : 12 }} transition={{ delay: 0.1 + i * 0.08, duration: 0.5, ease: [0.16, 1, 0.3, 1] }}>
            <span className="hold-how-n mono" aria-hidden="true">{i + 1}</span>
            <h3 className="hold-how-title">{s.title}</h3>
            <p>{s.text}</p>
          </motion.li>
        ))}
      </ol>
    </Tile>
  )
})
