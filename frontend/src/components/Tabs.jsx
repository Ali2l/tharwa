import { useId, useRef } from 'react'
import { motion } from 'motion/react'
import './Blocks.css'

/**
 * Tabs: a real tablist (one tab stop, arrow keys, Home and End), for switching views inside a page.
 * Props: value, onChange(value), tabs [{ value, label, count? }], label (aria-label), idBase (to link panels).
 * Pair each view with <TabPanel idBase value={tab.value} current={value}>.
 */
export function Tabs({ value, onChange, tabs, label, idBase }) {
  const auto = useId()
  const base = idBase ?? auto
  const box = useRef(null)
  const onKey = (e) => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key]
    if (step == null && e.key !== 'Home' && e.key !== 'End') return
    e.preventDefault()
    const i = tabs.findIndex((t) => t.value === value)
    const next = e.key === 'Home' ? 0 : e.key === 'End' ? tabs.length - 1 : (i + step + tabs.length) % tabs.length
    onChange(tabs[next].value)
    requestAnimationFrame(() => box.current?.querySelectorAll('[role=tab]')[next]?.focus())
  }
  return (
    <div ref={box} className="tabs" role="tablist" aria-label={label} data-local-keys onKeyDown={onKey}>
      {tabs.map((t) => {
        const on = t.value === value
        return (
          <button key={t.value} type="button" role="tab" id={`${base}-tab-${t.value}`} aria-controls={`${base}-panel-${t.value}`} aria-selected={on} tabIndex={on ? 0 : -1} className="tab" onClick={() => onChange(t.value)}>
            <span>{t.label}</span>{t.count != null && <span className="tab-count mono">{t.count}</span>}
            {on && <motion.i layoutId={`tab-${base}`} className="tab-line" transition={{ type: 'spring', stiffness: 520, damping: 40 }} />}
          </button>
        )
      })}
    </div>
  )
}

/** TabPanel: the content for one tab. Renders only when it is the current one. */
export function TabPanel({ idBase, value, current, children }) {
  if (value !== current) return null
  return <div role="tabpanel" id={`${idBase}-panel-${value}`} aria-labelledby={`${idBase}-tab-${value}`} tabIndex={0}>{children}</div>
}
