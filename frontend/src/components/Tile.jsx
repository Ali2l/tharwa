import { motion, useMotionValue, useSpring } from 'motion/react'
import { useStill, useSpotlight } from '../hooks/ui.jsx'
import { STRATEGY_VARS } from '../design/tokens.js'
import { ErrorBoundary } from './ErrorBoundary.jsx'
import './Tile.css'

export const tileVariants = {
  hidden: { opacity: 0, y: 28, scale: 0.985, filter: 'blur(10px)' },
  show: (i = 0) => ({
    opacity: 1, y: 0, scale: 1, filter: 'blur(0px)',
    // after the entrance no filter is left on the tile: any filter would trap position:fixed children (drawers, dialogs)
    transitionEnd: { filter: 'none' },
    transition: {
      delay: 0.12 + i * 0.07, type: 'spring', stiffness: 140, damping: 22, mass: 0.9,
      opacity: { delay: 0.12 + i * 0.07, duration: 0.5, ease: 'easeOut' },
      filter: { delay: 0.12 + i * 0.07, duration: 0.6, ease: 'easeOut' },
    },
  }),
}
const noop = () => {}
const MAX_TILT = 3.2

/**
 * Tile: the rounded, smoked-glass unit of the bento grid. Pointer spotlight, lit rim, soft inner glow.
 * Props: strategy ('hold'|'hunt'|'crypto') tints the glow with that identity; spot ("r g b") overrides;
 * span {base,md,lg,xl} = grid columns; order = place in the load choreography (0 first); beam = light
 * travelling round the rim; tilt = lean toward the pointer; flush = no padding; label = aria-label;
 * calm = no hover lift and no pointer light (use on tables and maps the owner reads while the pointer is over them).
 */
export function Tile({
  children, className = '', strategy, spot, order = 0, span, beam, beamColors, tilt, flush, calm, label, as = 'section', style, id, eager = false,
}) {
  const ref = useSpotlight()
  const still = useStill()
  const rx = useMotionValue(0)
  const ry = useMotionValue(0)
  const rotateX = useSpring(rx, { stiffness: 220, damping: 22 })
  const rotateY = useSpring(ry, { stiffness: 220, damping: 22 })
  const canTilt = tilt && !still && !calm
  const Comp = motion[as] ?? motion.section
  const vars = {
    ...(strategy ? STRATEGY_VARS[strategy] : null),
    ...(spot ? { '--spot': spot } : strategy ? { '--spot': 'var(--s-rgb)' } : null),
    ...(span?.base ? { '--c-base': span.base } : null),
    ...(span?.md ? { '--c-md': span.md } : null),
    ...(span?.lg ? { '--c-lg': span.lg } : null),
    ...(span?.xl ? { '--c-xl': span.xl } : null),
    ...(beamColors ? { '--beam-a': beamColors[0], '--beam-b': beamColors[1], '--beam-c': beamColors[2] } : null),
    ...(canTilt ? { rotateX, rotateY, transformPerspective: 1100 } : null),
    ...style,
  }
  return (
    <Comp
      ref={ref}
      id={id}
      aria-label={label}
      className={`tile ${flush ? 'tile--flush' : ''} ${calm ? 'tile--calm' : ''} ${className}`}
      style={vars}
      variants={tileVariants}
      custom={order}
      initial={still ? false : 'hidden'}
      {...(eager ? { animate: 'show' } : { whileInView: 'show', viewport: { once: true, amount: 0.06 } })}
      /* an onUpdate listener keeps these on Motion's JS clock (not WAAPI) so they finish deterministically */
      onUpdate={noop}
      whileHover={still || calm ? undefined : { y: -3 }}
      onPointerMove={canTilt ? (e) => {
        if (e.pointerType !== 'mouse') return
        const r = e.currentTarget.getBoundingClientRect()
        ry.set(((e.clientX - r.left) / r.width - 0.5) * MAX_TILT * 2)
        rx.set(-((e.clientY - r.top) / r.height - 0.5) * MAX_TILT * 2)
      } : undefined}
      onPointerLeave={canTilt ? () => { rx.set(0); ry.set(0) } : undefined}
    >
      {beam && <span aria-hidden="true" className="beam" />}
      <ErrorBoundary compact>{children}</ErrorBoundary>
    </Comp>
  )
}

/** Tile title row: small uppercase kicker above a display-tight title, optional aside on the right. */
export function TileHeader({ title, kicker, aside, level = 2 }) {
  const H = `h${level}`
  return (
    <header className="tile-head">
      <div className="tile-head-text">
        {kicker && <div className="label tile-kicker">{kicker}</div>}
        <H className="display-tight tile-title">{title}</H>
      </div>
      {aside && <div className="tile-aside">{aside}</div>}
    </header>
  )
}
