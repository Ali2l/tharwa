import { useEffect, useId, useRef } from 'react'
import { createPortal } from 'react-dom'
import { AnimatePresence, motion } from 'motion/react'
import { useStill } from '../hooks/ui.jsx'
import { Button } from './Button.jsx'
import './Blocks.css'

const FOCUSABLE = 'a[href], button:not([disabled]), input, select, textarea, [tabindex]:not([tabindex="-1"])'

/**
 * Drawer: a detail side panel (the right edge on laptops, a bottom sheet on phones). Rendered into document.body, so a page can open it
 * from anywhere. Esc and the backdrop close it; focus is trapped inside and handed back to whatever opened it.
 * Props: open, onClose, title, kicker, width (px, default 520), children, footer. Hunting uses it for #/hunt/:id.
 */
export function Drawer({ open, onClose, title, kicker, width = 520, children, footer }) {
  const still = useStill()
  const uid = useId()
  const box = useRef(null)
  const close = useRef(onClose)
  close.current = onClose
  useEffect(() => {
    if (!open) return
    const last = document.activeElement
    const t = setTimeout(() => (box.current?.querySelector('[data-autofocus]') ?? box.current?.querySelector(FOCUSABLE))?.focus(), 40)
    // a layer above the drawer (command menu, confirm step, token prompt) owns Esc and Tab: this listener runs first (capture), so it looks at what is open
    const layerOpen = () => document.querySelector('.modal-overlay, .palette-overlay, [cmdk-dialog], [cmdk-overlay]') != null
    const onKey = (e) => {
      if (e.defaultPrevented || layerOpen()) return
      if (e.key === 'Escape') { e.preventDefault(); close.current?.() }
      if (e.key !== 'Tab' || !box.current) return
      const f = [...box.current.querySelectorAll(FOCUSABLE)].filter((x) => x.offsetParent !== null)
      if (!f.length) return
      const first = f[0], end = f.at(-1)
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); end.focus() }
      else if (!e.shiftKey && document.activeElement === end) { e.preventDefault(); first.focus() }
    }
    window.addEventListener('keydown', onKey, true)
    document.documentElement.style.overflow = 'hidden'
    return () => { clearTimeout(t); window.removeEventListener('keydown', onKey, true); document.documentElement.style.overflow = ''; last?.focus?.() }
  }, [open])
  if (typeof document === 'undefined') return null
  return createPortal(
    <AnimatePresence>
      {open && (
        <motion.div className="drawer-overlay" initial={still ? false : { opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.2 }}
          onMouseDown={(e) => { if (e.target === e.currentTarget) close.current?.() }}>
          <motion.aside ref={box} className="drawer" role="dialog" aria-modal="true" aria-labelledby={`${uid}-t`} style={{ '--drawer-w': `${width}px` }}
            initial={still ? false : { x: 48, opacity: 0 }} animate={{ x: 0, opacity: 1 }} exit={{ x: 48, opacity: 0 }} transition={{ type: 'spring', stiffness: 380, damping: 36 }}>
            <header className="drawer-head">
              <div>{kicker && <div className="label">{kicker}</div>}<h2 id={`${uid}-t`} className="display-tight drawer-title">{title}</h2></div>
              <Button size="sm" aria-label="Close" onClick={onClose} data-autofocus>Close <span className="mono" aria-hidden="true">esc</span></Button>
            </header>
            <div className="drawer-body">{children}</div>
            {footer && <footer className="drawer-foot">{footer}</footer>}
          </motion.aside>
        </motion.div>
      )}
    </AnimatePresence>,
    document.body,
  )
}
