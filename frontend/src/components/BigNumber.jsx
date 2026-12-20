import { motion } from 'motion/react'
import { useLayoutEffect, useRef, useState } from 'react'
import { useStill } from '../hooks/ui.jsx'
import './BigNumber.css'

const DIGITS = '0123456789'
const LH = 1.08 // every glyph box shares this line height so baselines line up

/**
 * BigNumber: an odometer. Each digit sits in a fixed-width slot (the widest digit of the current
 * font) so the figure never shifts sideways while it rolls, and re-rolls when `text` changes.
 * Props: text (already formatted, e.g. "$105,310"); size 'hero'|'xl'|'lg'|'md'|'sm' (type scale);
 * delay/stagger/duration in seconds; rounds = extra full turns before landing (drama on the hero);
 * currency 'raised' sets the $ small and cap-aligned; tone 'up'|'down'|undefined colours the figure.
 * The odometer columns are decorative (aria-hidden, not selectable); a visually hidden copy of `text` is what screen readers read and what copy/paste gets.
 */
export function BigNumber({ text, size = 'lg', className = '', delay = 0, rounds = 0, stagger = 0.06, duration = 1.3, currency = 'inline', tone, glow }) {
  const still = useStill()
  const probe = useRef(null)
  const [slot, setSlot] = useState(null)
  useLayoutEffect(() => {
    const measure = () => {
      const el = probe.current
      if (!el) return
      let max = 0
      el.querySelectorAll('span').forEach((s) => (max = Math.max(max, s.getBoundingClientRect().width)))
      const fs = parseFloat(getComputedStyle(el).fontSize) || 16
      if (max > 0) setSlot(max / fs)
    }
    measure()
    document.fonts?.ready.then(measure)
  }, [size])

  const chars = [...text].map((c) => (c === ' ' ? '\u00A0' : c))
  const digitCount = chars.filter((c) => DIGITS.includes(c)).length
  let digitIndex = 0
  const column = Array.from({ length: 10 * (rounds + 1) }, (_, i) => DIGITS[i % 10])
  const box = { height: `${LH}em`, lineHeight: `${LH}em` }
  return (
    <span className={`bn bn--${size} ${tone ? `bn--${tone}` : ''} ${glow ? 'bn--glow' : ''} ${className}`} ><span className="sr-only">{text}</span>
      <span ref={probe} aria-hidden="true" className="bn-probe">
        {DIGITS.split('').map((d) => <span key={d}>{d}</span>)}
      </span>
      {chars.map((c, i) => {
        if (!DIGITS.includes(c)) {
          if (c === '$' && currency === 'raised') return <span key={i} aria-hidden="true" className="bn-cell bn-dollar" style={box}><span>$</span></span>
          return <span key={i} aria-hidden="true" className="bn-cell" style={box}>{c}</span>
        }
        const d = Number(c)
        const order = digitIndex++
        const target = rounds * 10 + d
        return (
          <span key={i} aria-hidden="true" className="bn-cell bn-digit" style={{ ...box, width: slot ? `${slot}em` : 'auto' }}>
            {slot === null ? (
              <span style={{ visibility: 'hidden' }}>{c}</span>
            ) : (
              <motion.span
                className="bn-col"
                initial={still ? false : { y: '0em' }}
                animate={{ y: `${-target * LH}em` }}
                transition={{ delay: delay + (digitCount - order) * stagger, duration, ease: [0.16, 1, 0.3, 1] }}
              >
                {column.map((n, k) => <span key={k} className="bn-cell" style={box}>{n}</span>)}
              </motion.span>
            )}
          </span>
        )
      })}
    </span>
  )
}
