import { useId, useState } from 'react'
import './Blocks.css'

/** Tooltip: a small explanation that shows on hover and keyboard focus (and hides on Esc). Wraps any element; `content` is short text. side 'top'|'bottom'. */
export function Tooltip({ content, children, side = 'top' }) {
  const id = useId()
  const [open, setOpen] = useState(true)
  return (
    <span className={`tip tip--${side} ${open ? '' : 'is-dismissed'}`} onPointerEnter={() => setOpen(true)} onFocus={() => setOpen(true)}
      onKeyDown={(e) => { if (e.key === 'Escape') setOpen(false) }} aria-describedby={id}>
      {children}
      <span id={id} role="tooltip" className="tip-pop">{content}</span>
    </span>
  )
}
