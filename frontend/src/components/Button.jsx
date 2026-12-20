import { motion } from 'motion/react'
import './Button.css'

/** Button. Pass aria-disabled to block clicks without losing focus. variant: 'ghost' (default) | 'solid' (white) | 'warn' | 'up' | 'danger'. size 'md'|'sm'. icon: node placed before the label. */
export function Button({ variant = 'ghost', size = 'md', icon, children, className = '', onClick, ...rest }) {
  // aria-disabled (not `disabled`) keeps keyboard focus on the button while it works: a focused button that turns disabled drops focus to the page
  const blocked = rest['aria-disabled'] === true || rest['aria-disabled'] === 'true'
  return (
    <motion.button type="button" whileTap={{ scale: 0.95 }} transition={{ type: 'spring', stiffness: 500, damping: 30 }}
      className={`btn btn--${variant} btn--${size} ${className}`} onClick={blocked ? undefined : onClick} {...rest}>
      {icon}
      {children && <span>{children}</span>}
    </motion.button>
  )
}

export const Icon = {
  pause: <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><rect x="2.2" y="1.8" width="2.6" height="8.4" rx="0.8" fill="currentColor" /><rect x="7.2" y="1.8" width="2.6" height="8.4" rx="0.8" fill="currentColor" /></svg>,
  play: <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M3 1.8v8.4L10 6z" fill="currentColor" /></svg>,
  search: <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><circle cx="7" cy="7" r="4.75" fill="none" stroke="currentColor" strokeWidth="1.6" /><path d="M10.5 10.5 14 14" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>,
  refresh: <svg width="13" height="13" viewBox="0 0 14 14" aria-hidden="true"><path d="M11.8 5.2A5 5 0 1 0 12 8.4" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /><path d="M12.2 1.8v3.6H8.6" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" /></svg>,
  key: <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><circle cx="5" cy="8" r="3.2" fill="none" stroke="currentColor" strokeWidth="1.6" /><path d="M8.2 8H15M12.5 8v2.6M14.6 8v1.8" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>,
  overview: <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><rect x="2" y="2" width="6" height="8" rx="2" fill="none" stroke="currentColor" strokeWidth="1.5" /><rect x="10" y="2" width="6" height="5" rx="2" fill="none" stroke="currentColor" strokeWidth="1.5" /><rect x="2" y="12" width="6" height="4" rx="2" fill="none" stroke="currentColor" strokeWidth="1.5" /><rect x="10" y="9" width="6" height="7" rx="2" fill="none" stroke="currentColor" strokeWidth="1.5" /></svg>,
  hold: <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><path d="M3 15V8l6-5 6 5v7z" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" /><path d="M7 15v-4h4v4" fill="none" stroke="currentColor" strokeWidth="1.5" /></svg>,
  hunt: <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><circle cx="9" cy="9" r="6" fill="none" stroke="currentColor" strokeWidth="1.5" /><circle cx="9" cy="9" r="2.2" fill="none" stroke="currentColor" strokeWidth="1.5" /><path d="M9 1v3M9 14v3M1 9h3M14 9h3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>,
  crypto: <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><path d="M2 12l4-5 3 3 4-6 3 4" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" /><path d="M2 16h14" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>,
  reports: <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><path d="M4 2h7l4 4v10H4z" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" /><path d="M7 11v3M10 9v5M13 12v2" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>,
  copy: <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 1.6 15 14H1z" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" /><path d="M8 6.2v3.6M8 11.7v.2" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" /></svg>,
  today: <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><rect x="2.5" y="3.5" width="13" height="12" rx="3" fill="none" stroke="currentColor" strokeWidth="1.5" /><path d="M2.8 7.6h12.4M6 2v3M12 2v3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /><circle cx="9" cy="11.4" r="1.5" fill="currentColor" /></svg>,
  needs: <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><path d="M4 13.5V8a5 5 0 0 1 10 0v5.5l1.2 1.5H2.8z" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" /><path d="M7.4 16.6a1.8 1.8 0 0 0 3.2 0" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>,
  decisions: <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><path d="M3 3.5h12M3 9h7M3 14.5h12" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /><path d="m11.6 8.8 1.6 1.6 3-3.2" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" /></svg>,
  readiness: <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><rect x="3.5" y="2.8" width="11" height="13" rx="2.4" fill="none" stroke="currentColor" strokeWidth="1.5" /><path d="m6.6 9.6 1.6 1.6 3.2-3.4" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" /></svg>,
  system: <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><circle cx="9" cy="9" r="2.6" fill="none" stroke="currentColor" strokeWidth="1.5" /><path d="M9 1.5v2.2M9 14.3v2.2M1.5 9h2.2M14.3 9h2.2M3.7 3.7l1.6 1.6M12.7 12.7l1.6 1.6M3.7 14.3l1.6-1.6M12.7 5.3l1.6-1.6" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>,
}
