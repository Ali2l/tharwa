import { useEffect, useMemo, useState } from 'react'
import { useShellData } from '../state/ShellData.jsx'
import { TERMS } from '../data/glossary.js'
import { hhmm } from '../utils/figures.js'
import { asOfText, closeDayText, dayTile, isStale, lastCloseDay, liveFigure, liveWords, pricedNote } from '../data/live.js'
import { Tooltip } from './Tooltip.jsx'
import './LiveLine.css'

/** What the live estimate says for one scope ('total' | 'hold' | 'hunt' | 'crypto'): null, { kind: 'pending' } or { kind: 'figure', ... } (see data/live.js). */
export function useLiveFigure(scope) {
  const { live } = useShellData()
  return useMemo(() => liveFigure(live.data, scope, { nullPolls: live.nullPolls }), [live.data, live.nullPolls, scope])
}

/** A clock that moves once every 15 seconds: enough to notice a five-minute-old answer. */
function useCoarseNow() {
  const [now, setNow] = useState(() => new Date())
  useEffect(() => {
    const t = setInterval(() => setNow(new Date()), 15_000)
    return () => clearInterval(t)
  }, [])
  return now
}

/**
 * "Right now about $136,040 · up $1,499 (+1.1%) today", a small pulsing dot, an "estimate" tag and "as of 22:27".
 * Always secondary to the official figure above it. Draws nothing when there is nothing to say; "getting prices…" while the first prices are awaited;
 * dimmed with "prices from 21:55" when the answer is more than five minutes old.
 * Props: scope, size 'md' (heroes) | 'sm' (strategy tiles), showTag (default true), className.
 */
export function LiveLine({ scope = 'total', size = 'md', className = '' }) {
  const fig = useLiveFigure(scope)
  const now = useCoarseNow()
  if (!fig) return null
  if (fig.kind === 'pending') {
    if (size === 'sm') return null // the strategy tiles wait quietly; the big line says it
    return <div className={`live-line live-line--${size} is-pending ${className}`}><i className="live-dot" aria-hidden="true" /><span className="live-wait">{TERMS.gettingPrices.label}</span></div>
  }
  const words = liveWords(fig)
  const stale = isStale(fig.asOf, now)
  const note = pricedNote(fig)
  if (size === 'sm') {
    // compact tile layout: the value on the first line; the change and a small "estimate · 23:12" on the second
    return (
      <div className={`live-line live-line--sm is-${fig.direction} ${stale ? 'is-stale' : ''} ${className}`}>
        <i className="live-dot" aria-hidden="true" />
        <span className="live-stack">
          <span className="live-lead">{words.lead} <b className="mono live-value">{words.value}</b></span>
          <span className="live-sub">
            <span className={`live-move mono ${fig.direction === 'up' ? 'up' : fig.direction === 'down' ? 'down' : 'flat'}`}>{words.move}</span>
            <Tooltip content={TERMS.estimate.hint} side="bottom"><span className="live-mini mono" tabIndex={0}>{stale ? `estimate · prices from ${hhmm(fig.asOf)}` : `estimate · ${hhmm(fig.asOf)}`}</span></Tooltip>
            {note && <span className="live-note mono">{note}</span>}
          </span>
        </span>
      </div>
    )
  }
  return (
    <div className={`live-line live-line--${size} is-${fig.direction} ${stale ? 'is-stale' : ''} ${className}`}>
      <i className="live-dot" aria-hidden="true" />
      <span className="live-text">
        <span className="live-lead">{words.lead} <b className="mono live-value">{words.value}</b></span>
        <span className="live-sep" aria-hidden="true">·</span><span className={`live-move mono ${fig.direction === 'up' ? 'up' : fig.direction === 'down' ? 'down' : 'flat'}`}>{words.move}</span>
      </span>
      <span className="live-meta">
        <Tooltip content={TERMS.estimate.hint} side="bottom"><span className="live-tag" tabIndex={0}>{TERMS.estimate.label}</span></Tooltip>
        <span className="live-asof mono">{asOfText(fig.asOf, now)}</span>
        {note && <span className="live-note mono">{note}</span>}
      </span>
    </div>
  )
}

/** The day of the last close ("Fri 27 Nov") from the saved closes and the since-launch market bars; null when the page has none (never the clock). */
export function useCloseDay(daily) {
  const { intraday } = useShellData()
  const now = useCoarseNow()
  const minute = Math.floor(now.getTime() / 60_000)
  return useMemo(() => closeDayText(lastCloseDay({ intraday: intraday.data, daily, now: new Date(minute * 60_000) })), [intraday.data, daily, minute])
}

/** Today's server-computed figure, or null so the page keeps its usual official figure. */
export function useDayTile(scope) {
  const { live } = useShellData()
  return useMemo(() => dayTile(live.data, scope), [live.data, scope])
}

/** The label over an official total: "At the last close · Fri 27 Nov" (the day only when the page knows it). The hint explains official against estimate. */
export function CloseLabel({ daily, className = '' }) {
  const day = useCloseDay(daily)
  return (
    <div className={`label live-closelabel ${className}`}>
      <Tooltip content={TERMS.atLastClose.hint} side="bottom"><span className="live-closetext" tabIndex={0}>{TERMS.atLastClose.label}</span></Tooltip>
      {day && <span className="live-closeday"> · {day}</span>}
    </div>
  )
}

/** A quiet line "At the last close · Fri 27 Nov" under a strategy's value label (renders nothing without a day). */
export function CloseDay({ daily, className = '' }) {
  const day = useCloseDay(daily)
  return day ? <div className={className}>{TERMS.atLastClose.label} · {day}</div> : null
}
