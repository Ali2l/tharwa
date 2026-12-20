import { useEffect, useRef, useState, useId } from 'react'
import { createPortal } from 'react-dom'
import { AnimatePresence, motion } from 'motion/react'
import { useStill } from '../hooks/ui.jsx'
import { Button, Icon } from './Button.jsx'
import './Controls.css'

/** Seg: segmented control (radio group). options: [{ value, label, hint? }]. One tab stop; arrow keys, Home and End move the choice. */
export function Seg({ value, options, onChange, label, size = 'md' }) {
  const id = useId()
  const box = useRef(null)
  const hasValue = options.some((o) => o.value === value) // when nothing is chosen the first option stays the tab stop
  const onKey = (e) => {
    const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key]
    if (step == null && e.key !== 'Home' && e.key !== 'End') return
    e.preventDefault()
    const i = options.findIndex((o) => o.value === value)
    const next = e.key === 'Home' ? 0 : e.key === 'End' ? options.length - 1 : (i + step + options.length) % options.length
    onChange(options[next].value)
    requestAnimationFrame(() => box.current?.querySelectorAll('[role=radio]')[next]?.focus())
  }
  return (
    <div ref={box} className={`seg seg--${size}`} role="radiogroup" aria-label={label} data-local-keys onKeyDown={onKey}>
      {options.map((o) => (
        <button key={o.value} type="button" role="radio" aria-checked={value === o.value} tabIndex={(hasValue ? value === o.value : o === options[0]) ? 0 : -1} className="seg-btn" title={o.hint} onClick={() => onChange(o.value)}>
          {value === o.value && <motion.i layoutId={`seg-${id}`} className="seg-thumb" transition={{ type: 'spring', stiffness: 520, damping: 40 }} />}
          <span>{o.label}</span>
        </button>
      ))}
    </div>
  )
}

/** Skeleton: shimmering placeholder block. Give it width/height (CSS values) and optional radius. */
export function Skeleton({ width = '100%', height = 16, radius = 8, className = '', style }) {
  return <span className={`skeleton ${className}`} style={{ width, height, borderRadius: radius, ...style }} aria-hidden="true" />
}

/** EmptyState: nothing to show, or something failed. tone 'quiet' | 'error'. action: { label, onClick }. */
export function EmptyState({ title, detail, tone = 'quiet', action, icon, compact = false }) {
  return (
    <div className={`empty empty--${tone} ${compact ? 'empty--compact' : ''}`} role={tone === 'error' ? 'alert' : undefined}>
      <span className="empty-mark" aria-hidden="true">{icon ?? (tone === 'error' ? '!' : '∅')}</span>
      <div className="empty-title">{title}</div>
      {detail && <div className="empty-detail">{detail}</div>}
      {action && <Button size="sm" onClick={action.onClick}>{action.label}</Button>}
    </div>
  )
}

/**
 * ConfirmDialog: modal with a focus trap and Esc to cancel. Rendered into document.body (a portal), so it can be
 * used inside any page or tile without being clipped. Focus starts on the safe button (cancel), because the
 * confirm action is the consequential one; pass `initialFocus="confirm"` to flip that.
 * Props: open, title, pills (short strings, shown instead of a paragraph), confirmLabel, cancelLabel,
 * line (one short sentence under the title), glyph (true: a round pause/play mark above the title, tinted by tone),
 * tone 'warn'|'up'|'danger' (confirm button colour), onConfirm, onCancel, initialFocus 'cancel'|'confirm'.
 */
export function ConfirmDialog({ open, title, line, glyph, pills = [], confirmLabel = 'Confirm', cancelLabel = 'Cancel', tone = 'warn', onConfirm, onCancel, initialFocus = 'cancel' }) {
  const still = useStill()
  const uid = useId()
  const confirmRef = useRef(null)
  const cancelRef = useRef(null)
  const boxRef = useRef(null)
  const cancelFn = useRef(onCancel)
  cancelFn.current = onCancel // always the latest handler, without re-running the focus effect on every render
  useEffect(() => {
    if (!open) return
    const last = document.activeElement
    const t = setTimeout(() => (initialFocus === 'confirm' ? confirmRef : cancelRef).current?.focus(), 30)
    const onKey = (e) => {
      if (e.key === 'Escape') { e.preventDefault(); cancelFn.current?.() }
      if (e.key === 'Tab' && boxRef.current) {
        const f = boxRef.current.querySelectorAll('button:not([disabled]), input:not([disabled])')
        if (!f.length) return
        const first = f[0], end = f[f.length - 1]
        if (e.shiftKey && document.activeElement === first) { e.preventDefault(); end.focus() }
        else if (!e.shiftKey && document.activeElement === end) { e.preventDefault(); first.focus() }
      }
    }
    window.addEventListener('keydown', onKey)
    return () => { clearTimeout(t); window.removeEventListener('keydown', onKey); if (last?.isConnected && last !== document.body && !last.disabled) last.focus?.(); else document.getElementById('main')?.focus() }
  }, [open, initialFocus])
  if (typeof document === 'undefined') return null
  return createPortal(
    <AnimatePresence>
      {open && (
        <motion.div className="modal-overlay" initial={still ? false : { opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.18 }}
          onMouseDown={(e) => { if (e.target === e.currentTarget) cancelFn.current?.() }}>
          <motion.div ref={boxRef} className={`modal ${glyph ? `modal--${tone}` : ''}`} role="alertdialog" aria-modal="true" aria-labelledby={`${uid}-t`} aria-describedby={line ? `${uid}-l` : pills.length ? `${uid}-p` : undefined}
            initial={still ? false : { opacity: 0, y: 14, scale: 0.97 }} animate={{ opacity: 1, y: 0, scale: 1 }} exit={{ opacity: 0, y: 8, scale: 0.98 }}
            transition={{ type: 'spring', stiffness: 420, damping: 32 }}>
            {glyph && <div className="modal-glyph" aria-hidden="true">{tone === 'up' ? Icon.play : Icon.pause}</div>}
            <h2 id={`${uid}-t`} className="display-tight modal-title">{title}</h2>
            {line && <p id={`${uid}-l`} className="modal-line">{line}</p>}
            {pills.length > 0 && <ul id={`${uid}-p`} className="modal-pills">{pills.map((p) => <li key={p} className="modal-pill">{p}</li>)}</ul>}
            <div className="modal-actions">
              <Button ref={cancelRef} onClick={onCancel}>{cancelLabel}</Button>
              <Button ref={confirmRef} variant={tone} onClick={onConfirm}>{confirmLabel}</Button>
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>,
    document.body,
  )
}

/**
 * TokenDialog: asks for the control token when a write answers 401 (the shell opens it; pages never render it).
 * Props: ask { action, target, wrong, busy } or null, actionLabel ("pause Hold"), onSubmit(token), onCancel. The token is kept for this browser session only.
 */
export function TokenDialog({ ask, actionLabel, onSubmit, onCancel }) {
  const still = useStill()
  const uid = useId()
  const inputRef = useRef(null)
  const boxRef = useRef(null)
  const cancelFn = useRef(onCancel)
  cancelFn.current = onCancel
  const [value, setValue] = useState('')
  const open = Boolean(ask)
  useEffect(() => { if (!open) setValue('') }, [open])
  useEffect(() => { if (ask?.wrong) inputRef.current?.select() }, [ask?.wrong])
  useEffect(() => {
    if (!open) return
    const last = document.activeElement
    const t = setTimeout(() => inputRef.current?.focus(), 30)
    const onKey = (e) => {
      if (e.key === 'Escape') { e.preventDefault(); cancelFn.current?.() }
      if (e.key === 'Tab' && boxRef.current) {
        const f = [...boxRef.current.querySelectorAll('button:not([disabled]), input:not([disabled])')]
        if (!f.length) return
        const first = f[0], end = f[f.length - 1]
        if (e.shiftKey && document.activeElement === first) { e.preventDefault(); end.focus() }
        else if (!e.shiftKey && document.activeElement === end) { e.preventDefault(); first.focus() }
      }
    }
    window.addEventListener('keydown', onKey)
    return () => { clearTimeout(t); window.removeEventListener('keydown', onKey); if (last?.isConnected && last !== document.body && !last.disabled) last.focus?.(); else document.getElementById('main')?.focus() }
  }, [open])
  if (typeof document === 'undefined') return null
  return createPortal(
    <AnimatePresence>
      {open && (
        <motion.div className="modal-overlay" initial={still ? false : { opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.18 }}
          onMouseDown={(e) => { if (e.target === e.currentTarget) cancelFn.current?.() }}>
          <motion.div ref={boxRef} className="modal" role="alertdialog" aria-modal="true" aria-labelledby={`${uid}-t`} aria-describedby={`${uid}-d`}
            initial={still ? false : { opacity: 0, y: 14, scale: 0.97 }} animate={{ opacity: 1, y: 0, scale: 1 }} exit={{ opacity: 0, y: 8, scale: 0.98 }}
            transition={{ type: 'spring', stiffness: 420, damping: 32 }}>
            <div className="modal-glyph modal-glyph--key" aria-hidden="true">{Icon.key}</div>
            <h2 id={`${uid}-t`} className="display-tight modal-title">Control token</h2>
            <p id={`${uid}-d`} className="modal-line">The bot needs its control token to {actionLabel}.</p>
            <form className="token-form" onSubmit={(e) => { e.preventDefault(); if (value.trim() && !ask?.busy) onSubmit(value.trim()) }}>
              <label className="label token-label" htmlFor={`${uid}-i`}>Token</label>
              <input ref={inputRef} id={`${uid}-i`} className={`token-input mono ${ask?.wrong ? 'is-wrong' : ''}`} type="password" autoComplete="off" spellCheck={false}
                value={value} onChange={(e) => setValue(e.target.value)} aria-invalid={ask?.wrong ? true : undefined} aria-describedby={ask?.wrong ? `${uid}-e` : undefined} />
              <div className="token-meta" aria-live="polite">
                {ask?.wrong ? <span id={`${uid}-e`} className="token-err">Wrong token</span> : <span className="token-keep">Kept until this tab closes</span>}
              </div>
              <div className="modal-actions">
                <Button onClick={onCancel}>Cancel</Button>
                <Button type="submit" variant="solid" icon={Icon.key} disabled={!value.trim() || ask?.busy}>{ask?.busy ? 'Checking' : 'Send'}</Button>
              </div>
            </form>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>,
    document.body,
  )
}

/** Toast: one short message at the bottom, auto-dismiss. Controlled by UIProvider.say(text). */
export function Toast({ toast }) {
  const still = useStill()
  const [shown, setShown] = useState(false)
  const id = toast?.id ?? 0
  useEffect(() => {
    if (!id) return
    setShown(true)
    const t = setTimeout(() => setShown(false), 3200)
    return () => clearTimeout(t)
  }, [id])
  if (typeof document === 'undefined') return null
  return createPortal(
    <div className="toast-region" aria-live="polite">
      <AnimatePresence>
        {toast && shown && (
          <motion.div key={toast.id} className="toast" initial={still ? false : { opacity: 0, y: 14 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: 8 }} transition={{ duration: 0.22 }} onClick={() => setShown(false)}>
            {toast.text}
          </motion.div>
        )}
      </AnimatePresence>
    </div>,
    document.body,
  )
}
