import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useUI } from '../state/ShellData.jsx'
import { VIEW_ONLY_NOTE } from '../data/telegramCommands.js'
import './CommandHint.css'

/** Copy text. The clipboard API only exists on secure addresses, so a plain http address falls back to a hidden text box. */
async function copyText(text) {
  try {
    if (navigator.clipboard?.writeText) { await navigator.clipboard.writeText(text); return true }
  } catch { /* fall through to the old way */ }
  try {
    const box = document.createElement('textarea')
    box.value = text
    box.setAttribute('readonly', '')
    box.style.cssText = 'position:fixed;top:0;left:0;opacity:0'
    document.body.appendChild(box)
    box.select()
    const ok = document.execCommand('copy')
    box.remove()
    return ok
  } catch { return false }
}

/** "Copy" button for a piece of text. Says "Copied" for a moment, or "Select it" when the device refuses. */
export function CopyButton({ text, label = 'Copy', className = '', buttonRef }) {
  const [state, setState] = useState('idle')
  const timer = useRef(0)
  useEffect(() => () => clearTimeout(timer.current), [])
  const go = async () => {
    const ok = await copyText(text)
    setState(ok ? 'done' : 'fail')
    clearTimeout(timer.current)
    timer.current = setTimeout(() => setState('idle'), 1800)
  }
  return (
    <button type="button" ref={buttonRef} className={`cmd-copy ${state === 'done' ? 'is-done' : ''} ${className}`} onClick={go} aria-label={`Copy ${text}`}>
      <span aria-live="polite">{state === 'done' ? 'Copied' : state === 'fail' ? 'Select it' : label}</span>
    </button>
  )
}

/** The command in a selectable box with its Copy button. */
export function CommandLine({ command, copyRef }) {
  return (
    <span className="cmd-line">
      <code className="cmd-code mono">{command}</code>
      <CopyButton text={command} buttonRef={copyRef} />
    </span>
  )
}

/** A small floating panel anchored under `anchor` (a ref). Drawn on the page body so no card or header can clip it. Closes on Esc and on a press outside. */
function Pop({ anchor, onClose, id, children, label }) {
  const pop = useRef(null)
  const [pos, setPos] = useState(null)
  const place = useCallback(() => {
    const a = anchor.current, p = pop.current
    if (!a || !p) return
    const r = a.getBoundingClientRect()
    const w = p.offsetWidth, h = p.offsetHeight, m = 10
    const left = Math.min(Math.max(m, r.left + r.width / 2 - w / 2), window.innerWidth - w - m)
    const below = r.bottom + 8
    const top = below + h > window.innerHeight - m && r.top - 8 - h > m ? r.top - 8 - h : below
    setPos({ left, top })
  }, [anchor])
  useLayoutEffect(() => { place() }, [place, children])
  useEffect(() => {
    const down = (e) => { if (!pop.current?.contains(e.target) && !anchor.current?.contains(e.target)) onClose(false) }
    const key = (e) => { if (e.key === 'Escape') onClose(true) }
    document.addEventListener('pointerdown', down)
    document.addEventListener('keydown', key)
    window.addEventListener('resize', place)
    window.addEventListener('scroll', place, true)
    return () => {
      document.removeEventListener('pointerdown', down)
      document.removeEventListener('keydown', key)
      window.removeEventListener('resize', place)
      window.removeEventListener('scroll', place, true)
    }
  }, [anchor, onClose, place])
  return createPortal(
    <div ref={pop} id={id} role="dialog" aria-label={label} className="cmd-pop" style={pos ? { left: pos.left, top: pos.top } : { left: 0, top: 0, visibility: 'hidden' }}>{children}</div>,
    document.body,
  )
}

/** Open/close state shared by every hint: a tap or Enter toggles it, a mouse resting on it shows it, Esc and a press outside close it. */
function useHint() {
  const [open, setOpen] = useState(false)
  const [pinned, setPinned] = useState(false)
  const anchor = useRef(null)
  const copyRef = useRef(null)
  const close = useCallback((back) => {
    setOpen(false); setPinned(false)
    if (back) anchor.current?.querySelector('button, [tabindex]')?.focus()
  }, [])
  const toggle = (e) => {
    if (pinned) { close(false); return }
    setOpen(true); setPinned(true)
    // opened from the keyboard (Enter or Space reports no pointer): move to Copy so Tab and Enter keep working
    if (e.detail === 0) setTimeout(() => copyRef.current?.focus(), 30)
  }
  const hover = {
    onPointerEnter: (e) => { if (e.pointerType === 'mouse') setOpen(true) },
    onPointerLeave: (e) => { if (e.pointerType === 'mouse' && !pinned) setOpen(false) },
  }
  return { open, anchor, copyRef, close, toggle, hover }
}

/**
 * CommandHint: wraps a control that is switched off because this device is view-only. Pressing or hovering it shows the Telegram command that
 * does the same job, with a Copy button. When writing is allowed (or there is no command) it renders the control untouched.
 * `lead` is the short line above the command.
 */
export function CommandHint({ command, lead = 'This device is view only. In the bot’s Telegram chat, send:', children }) {
  const ui = useUI()
  const h = useHint()
  if (!ui.isCopy || !command) return children
  return (
    <span className="cmd-wrap" ref={h.anchor} onClick={h.toggle} {...h.hover} aria-haspopup="dialog" aria-expanded={h.open}>
      {children}
      {h.open && (
        <Pop anchor={h.anchor} onClose={h.close} label="Use Telegram for this">
          <p className="cmd-lead">{lead}</p>
          <CommandLine command={command} copyRef={h.copyRef} />
        </Pop>
      )}
    </span>
  )
}

const LOCK = <svg width="11" height="11" viewBox="0 0 12 12" aria-hidden="true"><rect x="2.2" y="5.4" width="7.6" height="5.2" rx="1.4" fill="none" stroke="currentColor" strokeWidth="1.4" /><path d="M4 5.4V4a2 2 0 0 1 4 0v1.4" fill="none" stroke="currentColor" strokeWidth="1.4" /></svg>

/** The "View only" chip in the header, now a button: its panel says what this device cannot do and lists the Telegram commands that can. */
export function ViewOnlyChip() {
  const h = useHint()
  return (
    <span className="cmd-wrap bs-viewwrap" ref={h.anchor} {...h.hover}>
      <button type="button" className="bs-view" aria-haspopup="dialog" aria-expanded={h.open} aria-label="View only. How to pause or mark done from here" onClick={h.toggle}>
        {LOCK}<span className="bs-view-text">View only</span>
      </button>
      {h.open && (
        <Pop anchor={h.anchor} onClose={h.close} label="View only">
          <p className="cmd-lead">{VIEW_ONLY_NOTE}</p>
          <span className="cmd-list">
            {['/pause', '/resume', '/inbox'].map((c, i) => <CommandLine key={c} command={c} copyRef={i === 0 ? h.copyRef : undefined} />)}
          </span>
        </Pop>
      )}
    </span>
  )
}
