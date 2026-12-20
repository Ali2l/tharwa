import { NavLink, Outlet, useLocation } from 'react-router-dom'
import { AnimatePresence, motion } from 'motion/react'
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useShellData, useUI } from '../state/ShellData.jsx'
import { useStill } from '../hooks/ui.jsx'
import { Button, Icon } from './Button.jsx'
import { ConfirmDialog, TokenDialog, Toast } from './Controls.jsx'
import { ErrorBoundary } from './ErrorBoundary.jsx'
import { Pill, StatePill, Kbd } from './Pill.jsx'
import { ClockStrip } from './ClockStrip.jsx'
import { CommandHint, ViewOnlyChip } from './CommandHint.jsx'
import { controlCommand } from '../data/telegramCommands.js'
import { Ticker } from './Ticker.jsx'
import { CommandPalette } from './CommandPalette.jsx'
import { NAV } from './nav.js'
import { STRATEGY_LABEL } from '../design/tokens.js'
import { accountBadge, BOT_PAUSE_NOTES, strategyRows, tradingCount } from '../data/strategies.js'
import { mirrorBannerParts } from '../data/mirror.js'
import { hhmm, phaseLabel } from '../utils/figures.js'
import './AppShell.css'

const isMac = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent)
const HEALTH_LABEL = { disk: 'Disk', memory: 'Memory', internet: 'Internet', database: 'Database', broker: 'Broker' }

function Logo({ paused }) {
  return (
    <span className="logo" aria-hidden="true">
      <span className="logo-orb" style={{ filter: paused ? 'saturate(0.15)' : undefined }} />
      <svg width="20" height="20" viewBox="0 0 20 20"><path d="M3 15 L7 8 L10.5 12 L17 4" fill="none" stroke="var(--bg)" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" /></svg>
    </span>
  )
}

/** The health part of the status pill: "All systems OK", or the names of whatever is failing. */
function Health({ system }) {
  const h = system.data?.health
  if (!h) return system.error ? <span className="botstate-health is-bad"><i aria-hidden="true" /><span className="botstate-health-text">Health unknown</span></span> : null
  const checks = Object.entries(h)
  // null = not checked yet (just launched): that is unknown, never a failure
  if (checks.length && checks.every(([, ok]) => ok == null)) return <span className="botstate-health is-unknown" title="The health checks have not run yet"><i aria-hidden="true" /><span className="botstate-health-text">Not checked yet</span></span>
  const bad = checks.filter(([, ok]) => ok === false).map(([k]) => HEALTH_LABEL[k] ?? k)
  return (
    <span className={`botstate-health ${bad.length ? 'is-bad' : 'is-ok'}`} title={bad.length ? `Problem: ${bad.join(', ')}` : 'Disk, memory, internet, database and broker are fine'}>
      <i aria-hidden="true" /><span className="botstate-health-text">{bad.length === 0 ? 'All systems OK' : bad.length <= 2 ? `${bad.join(', ')} down` : `${bad.length} checks down`}</span>
    </span>
  )
}

/**
 * AppShell: the frame every page renders inside (<Outlet/>). Sticky top bar (brand, navigation, search, bot status, pause, pause banner),
 * then the market clocks and ticker (they scroll away), the page, the phone/tablet dock, command palette, confirm dialog, toast, sky background.
 * Pages never render any of this themselves. Each route is wrapped in an error boundary, so a broken page never removes the shell or the Pause button.
 */
export function AppShell() {
  const ui = useUI()
  const { overview, system, settings, mirror, requests } = useShellData()
  const still = useStill()
  const loc = useLocation()
  const [hoverNav, setHoverNav] = useState(null)
  const topRef = useRef(null)
  const mainRef = useRef(null)
  const dockRef = useRef(null)
  const navRef = useRef(null)
  const ulRef = useRef(null)
  const rightRef = useRef(null)
  const [fold, setFold] = useState(0) // how many of the last pages sit in the "More" menu
  const [moreOpen, setMoreOpen] = useState(false)
  const bot = overview.data?.bot
  const badge = overview.data ? accountBadge(overview.data) : null
  // New York market phase in plain words ('overnight' reads 'Market closed'); 'Connecting' only until the bot has answered
  const phase = overview.data ? phaseLabel(bot?.market_phase) ?? 'Phase unknown' : 'Connecting'
  const paused = ui.paused
  const openCount = (requests.data ?? []).filter((r) => r.status === 'open').length
  const notice = mirrorBannerParts(mirror.text)
  const busyAll = ui.pending.all != null
  const isCopyView = ui.blockReason === 'copy' // saved copy
  const viewOnly = ui.blockReason === 'remote' // opened on another address: the bot refuses writes from here
  const rows = strategyRows(overview.data, settings.data, paused).filter((r) => r.present)
  const word = (v) => { const t = String(v ?? 'waiting').replace(/_/g, ' '); return t.charAt(0).toUpperCase() + t.slice(1) }
  const idle = overview.data && !paused && rows.length > 0 && tradingCount(rows) === 0 // running, but nothing is trading

  // the same state as the chip, for the dot it turns into when the row is short of room
  const chipLabel = isCopyView ? 'Saved copy' : busyAll ? 'Working' : idle && bot?.state === 'running' ? `Running, 0 of ${rows.length} trading` : paused ? 'Paused' : word(bot?.state ?? 'waiting')
  const chipTone = isCopyView || paused || (idle && bot?.state === 'running') ? 'warn' : bot?.state === 'running' ? 'up' : 'neutral'
  // THE TOP BAR RULE. The row never overlaps, at any width: the nav group is the only part allowed to shrink (flex 1 1 0, min-width 0),
  // and when its pages do not fit the room left, the other parts give way in a fixed order, one step at a time, until they do:
  //   1 search becomes an icon   2 the market phase and the account tag go   3 the status words become dots   4 Pause becomes an icon   5 the logo loses its name
  // If the nine pages still do not fit, the last ones fold into a "More" menu. Measured on the real boxes (not guessed from widths),
  // so a two-digit badge, a wider chip ("Saved copy") or a late-loading font simply makes the next step happen.
  const fit = useCallback(() => {
    const top = topRef.current, nav = navRef.current, ul = ulRef.current
    if (!top || !nav || !ul) return
    if (getComputedStyle(nav).display === 'none') { // below 1024 the dock is the navigation: the top bar's own rules apply
      ;['search', 'phase', 'status', 'pause', 'brand'].forEach((name) => top.removeAttribute(`data-c-${name}`))
      setFold((f) => (f === 0 ? f : 0))
      return
    }
    const lis = [...ul.querySelectorAll(':scope > li[data-i]')]
    const more = ul.querySelector(':scope > .navmore')
    const apply = (level, k) => {
      ;['search', 'phase', 'status', 'pause', 'brand'].forEach((name, i) => top.toggleAttribute(`data-c-${name}`, level > i))
      lis.forEach((li, i) => { li.hidden = i >= lis.length - k })
      if (more) more.hidden = k === 0
    }
    const ok = () => ul.offsetWidth <= nav.clientWidth + 0.5
    let result = null
    for (let level = 0; level <= 5 && !result; level++) { apply(level, 0); if (ok()) result = { level, k: 0 } }
    for (let k = 1; k < lis.length && !result; k++) { apply(5, k); if (ok()) result = { level: 5, k } }
    if (!result) { result = { level: 5, k: lis.length - 1 }; apply(5, result.k) }
    setFold((f) => (f === result.k ? f : result.k))
  }, [])
  useLayoutEffect(() => { fit() }) // after every render: a new badge count, chip text or page changes the widths (cheap: the loop stops at the first fit)
  useEffect(() => {
    const top = topRef.current
    if (!top) return
    let raf = 0
    const again = () => { cancelAnimationFrame(raf); raf = requestAnimationFrame(fit) }
    const ro = new ResizeObserver(again)
    ro.observe(top)
    if (rightRef.current) ro.observe(rightRef.current)
    window.addEventListener('resize', again)
    document.fonts?.ready?.then(again)
    return () => { cancelAnimationFrame(raf); ro.disconnect(); window.removeEventListener('resize', again) }
  }, [fit])
  useEffect(() => { setMoreOpen(false) }, [loc.pathname])
  useEffect(() => {
    if (!moreOpen) return
    const away = (e) => { if (!e.target.closest?.('.navmore')) setMoreOpen(false) }
    const esc = (e) => { if (e.key === 'Escape') setMoreOpen(false) }
    document.addEventListener('pointerdown', away)
    document.addEventListener('keydown', esc)
    return () => { document.removeEventListener('pointerdown', away); document.removeEventListener('keydown', esc) }
  }, [moreOpen])

  // keep --shell-h equal to the sticky bar's height so focus and anchors never land underneath it
  useEffect(() => {
    const el = topRef.current
    if (!el) return
    const set = () => document.documentElement.style.setProperty('--shell-h', `${el.offsetHeight}px`)
    set()
    const ro = new ResizeObserver(set)
    ro.observe(el)
    return () => ro.disconnect()
  }, [])
  // a new page starts at the top, and screen readers hear the page change
  // (opening an idea, #/hunt -> #/hunt/:id, keeps the board where it is)
  const page = loc.pathname.split('/')[1] || 'overview'
  useEffect(() => { window.scrollTo(0, 0) }, [page])
  // the phone dock slides sideways: keep the current page's item in view
  useEffect(() => {
    const dock = dockRef.current
    const on = dock?.querySelector('.dock-item.is-active')
    if (!dock || !on || dock.scrollWidth <= dock.clientWidth) return
    dock.scrollTo({ left: on.offsetLeft - (dock.clientWidth - on.offsetWidth) / 2, behavior: 'auto' })
  }, [page])

  const folded = NAV.slice(NAV.length - fold)
  const foldedActive = fold > 0 ? folded.find((n) => (n.end ? loc.pathname === n.to : loc.pathname === n.to || loc.pathname.startsWith(`${n.to}/`))) : null
  const foldedBadge = folded.some((n) => n.badge === 'requests') ? openCount : 0
  return (
    <>
      <div className="sky" aria-hidden="true" />
      <div className="grain" aria-hidden="true" />
      <div className="freeze-drain" aria-hidden="true" />
      <div className="freeze-frame" aria-hidden="true" />
      <a className="skip" href="#main" onClick={(e) => { e.preventDefault(); mainRef.current?.focus() }}>Skip to content</a>

      <header className="shell-top" ref={topRef}>
        {notice && (
          <div className="mirror-banner" role="status">
            <div className="mirror-banner-in"><span className="mirror-banner-mark" aria-hidden="true">{Icon.copy}</span><b>{notice.lead}</b>{notice.rest && <span className="mirror-banner-rest">{notice.rest}</span>}</div>
          </div>
        )}
        <div className="topbar">
          <NavLink to="/" className="brand" aria-label="Tharwa overview"><Logo paused={paused} /><span className="display-tight brand-name">Tharwa</span></NavLink>
          <nav className="topnav" ref={navRef} aria-label="Main" onPointerLeave={() => setHoverNav(null)}>
            <ul ref={ulRef}>
              {NAV.map((n, i) => (
                <li key={n.to} data-i={i} hidden={i >= NAV.length - fold}>
                  <NavLink to={n.to} end={n.end} onPointerEnter={() => setHoverNav(n.to)} className={({ isActive }) => `navlink ${isActive ? 'is-active' : ''}`}>
                    {hoverNav === n.to && <motion.span layoutId="nav-hover" className="nav-hover" transition={{ type: 'spring', stiffness: 500, damping: 38 }} />}
                    <span className="navlink-label">{n.label}</span>
                    {n.badge === 'requests' && openCount > 0 && <span className="nav-badge mono" role="img" aria-label={`${openCount} open`}>{openCount}</span>}
                    <span className="navlink-key mono" aria-hidden="true">{i + 1}</span>
                  </NavLink>
                </li>
              ))}
              <li className="navmore" hidden={fold === 0}>
                <button type="button" className={`navlink navmore-btn ${foldedActive ? 'is-active' : ''}`} aria-haspopup="menu" aria-expanded={moreOpen} onClick={() => setMoreOpen((o) => !o)}>
                  <span className="navlink-label">{foldedActive ? foldedActive.label : 'More'}</span>
                  {foldedBadge > 0 && <span className="nav-badge mono" role="img" aria-label={`${foldedBadge} open`}>{foldedBadge}</span>}
                  <svg className="navmore-chev" width="10" height="10" viewBox="0 0 12 12" aria-hidden="true"><path d="m2.6 4.4 3.4 3.4 3.4-3.4" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" /></svg>
                </button>
                {moreOpen && fold > 0 && (
                  <ul className="navmore-menu" role="menu" aria-label="More pages">
                    {NAV.slice(NAV.length - fold).map((n) => (
                      <li key={n.to} role="none">
                        <NavLink to={n.to} role="menuitem" className={({ isActive }) => `navmore-item ${isActive ? 'is-active' : ''}`} onClick={() => setMoreOpen(false)}>
                          {Icon[n.icon]}<span>{n.label}</span>
                          {n.badge === 'requests' && openCount > 0 && <span className="nav-badge mono">{openCount}</span>}
                        </NavLink>
                      </li>
                    ))}
                  </ul>
                )}
              </li>
            </ul>
          </nav>
          <div className="topbar-right" ref={rightRef}>
            <button type="button" className="search-btn" onClick={() => ui.setPaletteOpen(true)} aria-label="Open command menu" aria-keyshortcuts={isMac ? 'Meta+K' : 'Control+K'}>
              {Icon.search}<span className="search-text">Search</span><span className="search-keys"><Kbd>{isMac ? '⌘' : 'Ctrl'}</Kbd><Kbd>K</Kbd></span>
            </button>
            <div className={`botstate ${paused ? 'is-paused' : ''}`} role="status" aria-live="polite">
              <span className="bs-chip">
                {isCopyView ? <Pill tone="warn" dot>Saved copy</Pill>
                  : busyAll ? <StatePill state="waiting" label={ui.pending.all === 'pause' ? 'Pausing…' : 'Resuming…'} />
                  : idle && bot?.state === 'running' ? <Pill tone="warn" dot>{`Running · 0 of ${rows.length} trading`}</Pill>
                  : <StatePill state={paused ? 'paused' : bot?.state === 'running' ? 'running' : bot?.state ?? 'waiting'} />}
              </span>
              <i className={`bs-dotmark is-${chipTone}`} title={chipLabel} role="img" aria-label={chipLabel} />
              {viewOnly && <ViewOnlyChip />}
              <span className="botstate-phase">{phase}</span>
              <Health system={system} />
              {badge && <span className={`botstate-account is-${badge.tone}`} title={badge.hint || badge.label}>{badge.short}</span>}
            </div>
            <CommandHint command={controlCommand('all', paused)}><Button variant={paused ? 'up' : 'ghost'} className="pausebtn" icon={paused ? Icon.play : Icon.pause} aria-label={paused ? 'Resume the bot' : 'Pause the bot'} aria-disabled={ui.isCopy || busyAll || undefined}
              onClick={() => (paused ? ui.setPaused(false) : ui.askControl('pause', 'all'))}>
              <span className="pausebtn-text">{busyAll ? (paused ? 'Resuming…' : 'Pausing…') : paused ? 'Resume bot' : 'Pause bot'}</span>
            </Button></CommandHint>
          </div>
        </div>
        <AnimatePresence initial={false}>
          {paused && (
            <motion.div className="pause-banner" role="status" initial={still ? false : { height: 0, opacity: 0 }} animate={{ height: 'auto', opacity: 1 }} exit={{ height: 0, opacity: 0 }} transition={{ duration: 0.35, ease: [0.16, 1, 0.3, 1] }}>
              <div className="pause-banner-in">
                <span className="pause-glyph" aria-hidden="true">{Icon.pause}</span>
                <b>Paused</b>
                <span className="pause-chips">{BOT_PAUSE_NOTES.map((n) => <span key={n}>{n}</span>)}{ui.pausedAt && <span className="mono">since {hhmm(ui.pausedAt)}</span>}</span>
                <CommandHint command="/resume"><Button size="sm" variant="warn" aria-disabled={ui.isCopy || undefined} onClick={() => ui.setPaused(false)}>Resume</Button></CommandHint>
              </div>
            </motion.div>
          )}
        </AnimatePresence>
      </header>

      <div className="instruments">
        <ClockStrip />
        <Ticker />
      </div>

      <main id="main" ref={mainRef} tabIndex={-1} className="page" key={page}>
        <ErrorBoundary resetKey={loc.pathname}><Outlet /></ErrorBoundary>
      </main>

      <nav className="dock" aria-label="Main (compact)" ref={dockRef}>
        {NAV.map((n) => (
          <NavLink key={n.to} to={n.to} end={n.end} className={({ isActive }) => `dock-item ${isActive ? 'is-active' : ''}`}>
            <span className="dock-icon">{Icon[n.icon]}{n.badge === 'requests' && openCount > 0 && <span className="nav-badge nav-badge--dock mono" role="img" aria-label={`${openCount} open`}>{openCount}</span>}</span><span>{n.label}</span>
          </NavLink>
        ))}
      </nav>

      <CommandPalette />
      <ConfirmDialog open={!ui.isCopy && ui.ask != null} glyph title={ui.askCopy?.title ?? ''} line={ui.askCopy?.line} pills={ui.askCopy?.pills} confirmLabel={ui.askCopy?.confirmLabel} cancelLabel={ui.askCopy?.cancelLabel} tone={ui.askCopy?.tone ?? 'warn'}
        onCancel={ui.cancelAsk} onConfirm={ui.confirmAsk} />
      <TokenDialog ask={ui.isCopy ? null : ui.tokenAsk} actionLabel={ui.tokenAsk ? (ui.tokenAsk.label ?? `${ui.tokenAsk.action} ${ui.tokenAsk.target === 'all' ? 'the bot' : STRATEGY_LABEL[ui.tokenAsk.target]}`) : ''} onSubmit={ui.submitToken} onCancel={ui.cancelToken} />
      <Toast toast={ui.toast} />
    </>
  )
}
