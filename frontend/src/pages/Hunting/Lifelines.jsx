import { memo, useId, useMemo, useState } from 'react'
import { motion } from 'motion/react'
import { NavLink } from 'react-router-dom'
import { scaleLinear } from 'd3-scale'
import { Tile, TileHeader, Delta, EmptyState, Skeleton } from '../../components'
import { useMeasure, useStill } from '../../hooks/ui.jsx'
import { dayMonth, num, pct, pts } from '../../utils/figures.js'
import { Conviction } from './bits.jsx'
import { CONVICTION_LEVEL, GROUPS, STATUS_NOTE, ideaFigures, nyDay, toDate } from './derive.js'

const DAY = 86_400_000
const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
const H = 28, CY = 14
const BAR = { 1: 7, 2: 9, 3: 12 }

/** Each idea's life on one shared calendar: before entry (dashed), held (glowing bar), what is left to its deadline (dotted, flag).
    Grouped like the board. The centrepiece of the page; a lane opens the idea. */
export const Lifelines = memo(function Lifelines({ groups, asOf, play, selectedId, loading, error, onRetry }) {
  const gid = useId().replace(/:/g, '')
  const [ref, { width }] = useMeasure()
  const [hot, setHot] = useState(null)
  const all = useMemo(() => (groups ? [...groups.waiting, ...groups.open, ...groups.closed] : []), [groups])
  const now = asOf ?? new Date()

  const dom = useMemo(() => {
    const t = []
    for (const i of all) for (const v of [i.created_at, i.opened_at, i.closed_at, i.proposal?.deadline]) { const d = toDate(v); if (d) t.push(d.getTime()) }
    t.push(now.getTime())
    if (!all.length) return null
    return [Math.min(...t) - 3 * DAY, Math.max(...t) + 4 * DAY]
  }, [all, now])

  const x = useMemo(() => (dom && width ? scaleLinear().domain(dom).range([0, width]) : null), [dom, width])
  const months = useMemo(() => {
    if (!dom) return []
    const out = []
    const s = new Date(dom[0])
    for (let d = new Date(Date.UTC(s.getUTCFullYear(), s.getUTCMonth() + 1, 1)); d.getTime() < dom[1]; d = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 1))) out.push(d)
    return out
  }, [dom])
  const hotIdea = hot != null ? all.find((t) => t.id === hot) : null
  let laneIndex = 0

  return (
    <Tile id="hunt-timeline" order={2} strategy="hunt" calm label="Idea timeline" span={{ base: 12 }} className="hunt-life">
      <TileHeader kicker="Every idea" title="Idea timeline" aside={<span className="hunt-life-count mono">{all.length ? `${all.length} ideas` : ''}</span>} />
      <div className="hunt-life-readout" aria-live="off">
        {hotIdea ? <Readout t={hotIdea} now={now} /> : (
          <ul className="hunt-life-legend" aria-label="Key">
            <li><i className="hunt-lg-pre" aria-hidden="true" />Before buying</li>
            <li><i className="hunt-lg-held" aria-hidden="true" />Held</li>
            <li><i className="hunt-lg-done" aria-hidden="true" />Closed</li>
            <li><i className="hunt-lg-left" aria-hidden="true" />To the deadline</li>
            <li><i className="hunt-lg-today" aria-hidden="true" />Today</li>
          </ul>
        )}
      </div>
      {error && !groups ? <EmptyState compact tone="error" title="Ideas could not load" action={{ label: 'Try again', onClick: onRetry }} />
        : loading ? <div className="hunt-life-skel">{[0, 1, 2, 3, 4].map((i) => <Skeleton key={i} height={26} radius={8} />)}</div>
        : !all.length ? <EmptyState compact title="No ideas yet" />
        : (
          <div className="hunt-life-chart">
            <div className="hunt-life-grid" aria-hidden="true">
              {x && <Grid x={x} months={months} now={now} play={play} gid={gid} />}
            </div>
            <div className="hunt-life-axis" aria-hidden="true">
              <span />
              <div className="hunt-life-axis-track" ref={ref}>
                {x && <AxisLabels x={x} dom={dom} months={months} now={now} />}
              </div>
              <span />
            </div>
            {GROUPS.map((g) => groups[g.key].length > 0 && (
              <section key={g.key} className="hunt-life-group" aria-label={g.label}>
                <div className="hunt-life-ghead"><i className={`hunt-gmark is-${g.key}`} aria-hidden="true" /><span>{g.label}</span><span className="mono hunt-life-gn">{groups[g.key].length}</span></div>
                <ol>
                  {groups[g.key].map((t) => (
                    <Lane key={t.id} t={t} x={x} w={width} now={now} play={play} i={laneIndex++} selected={String(selectedId) === String(t.id)} onHot={setHot} fill={`url(#${gid}-bar)`} />
                  ))}
                </ol>
              </section>
            ))}
          </div>
        )}
    </Tile>
  )
})

/** Month labels and the Today pill. The pill leans away from a month line that sits close to it, so neither hides the other. */
function AxisLabels({ x, dom, months, now }) {
  const xn = x(now.getTime())
  const right = months.find((m) => x(m.getTime()) >= xn && x(m.getTime()) - xn < 70)
  const left = [...months].reverse().find((m) => x(m.getTime()) < xn && xn - x(m.getTime()) < 70)
  const anchor = right && !left ? 'end' : left && !right ? 'start' : 'center'
  const W = 96 // the pill's width, for hiding labels it would cover
  const covered = (lx) => (anchor === 'end' ? lx > xn - W - 4 && lx < xn + 2 : anchor === 'start' ? lx > xn - 2 && lx < xn + W : Math.abs(lx - xn) < W / 2 + 34)
  const first = !months.length || x(months[0].getTime()) > 56
  return (
    <>
      {first && !covered(0) && <span className="hunt-life-month mono" style={{ left: 0 }}>{MON[new Date(dom[0]).getUTCMonth()]}</span>}
      {months.map((m) => { const lx = x(m.getTime()); return covered(lx + 6) && !(anchor === 'end' && lx >= xn) && !(anchor === 'start' && lx < xn) ? null : <span key={m.getTime()} className="hunt-life-month mono" style={{ left: lx }}>{MON[m.getUTCMonth()]}</span> })}
      <span className={`hunt-life-today mono is-${anchor}`} style={{ left: xn }}>Today {nyDay(now)}</span>
    </>
  )
}

function Readout({ t, now }) {
  const f = ideaFigures(t, now)
  const d = nyDay
  return (
    <dl className="hunt-life-facts mono">
      <div className="hunt-life-fact is-title"><dt className="sr-only">Idea</dt><dd>{t.proposal?.title ?? '–'}</dd></div>
      <div className="hunt-life-fact"><dt>Created</dt><dd>{d(t.created_at)}</dd></div>
      {t.opened_at && <div className="hunt-life-fact"><dt>Opened</dt><dd>{d(t.opened_at)}</dd></div>}
      {t.closed_at && <div className="hunt-life-fact"><dt>Closed</dt><dd>{d(t.closed_at)}</dd></div>}
      <div className="hunt-life-fact"><dt>Deadline</dt><dd>{d(t.proposal?.deadline)}</dd></div>
      {f.days != null && <div className="hunt-life-fact"><dt>Held</dt><dd>{num(f.days, 0)} days</dd></div>}
    </dl>
  )
}

function Grid({ x, months, now, play, gid }) {
  const still = useStill()
  const xn = x(now.getTime())
  return (
    <svg width="100%" height="100%" preserveAspectRatio="none" style={{ overflow: 'visible' }}>
      {months.map((m) => <line key={m.getTime()} x1={x(m.getTime())} x2={x(m.getTime())} y1="0" y2="100%" className="hunt-life-gridline" />)}
      <motion.rect x={xn - 14} width="28" y="0" height="100%" fill={`url(#${gid}-today)`} initial={still ? false : { opacity: 0 }} animate={{ opacity: play ? 1 : 0 }} transition={{ delay: 0.4, duration: 0.8 }} />
      <defs>
        <linearGradient id={`${gid}-today`} x1="0" x2="1"><stop offset="0" stopColor="var(--accent)" stopOpacity="0" /><stop offset="0.5" stopColor="var(--accent)" stopOpacity="0.09" /><stop offset="1" stopColor="var(--accent)" stopOpacity="0" /></linearGradient>
        <linearGradient id={`${gid}-bar`} x1="0" x2="1"><stop offset="0" stopColor="var(--hunt)" stopOpacity="0.35" /><stop offset="0.7" stopColor="var(--hunt)" stopOpacity="0.85" /><stop offset="1" stopColor="var(--hunt-ink)" /></linearGradient>
      </defs>
      <motion.line x1={xn} x2={xn} y1="0" y2="100%" className="hunt-life-todayline" style={{ originY: 0 }}
        initial={still ? false : { scaleY: 0, opacity: 0 }} animate={{ scaleY: play ? 1 : 0, opacity: play ? 1 : 0 }} transition={{ delay: 0.25, duration: 0.9, ease: [0.65, 0, 0.35, 1] }} />
    </svg>
  )
}

/** One idea. An anchor (opens the idea) with the title, its track and its figure. */
const Lane = memo(function Lane({ t, x, w, now, play, i, selected, onHot, fill }) {
  const still = useStill()
  const f = ideaFigures(t, now)
  const g = f.group
  const lvl = CONVICTION_LEVEL[t.proposal?.conviction] ?? 1
  const created = toDate(t.created_at), opened = toDate(t.opened_at), closed = toDate(t.closed_at), dl = toDate(t.proposal?.deadline)
  const note = STATUS_NOTE[t.status]
  const title = t.proposal?.title ?? 'Untitled idea'
  const label = g === 'waiting'
    ? `${title}: waiting for a sign, deadline ${dl ? dayMonth(dl) : 'unknown'}`
    : `${title}: ${g}${note ? ` (${note.toLowerCase()})` : ''}, ${g === 'open' ? 'return so far' : 'result'} ${pct(f.result, 1)}, ${pts(f.rel, 1)} ahead or behind the S&P 500${f.days != null ? `, held ${f.days} market days` : ''}`

  let track = null
  if (x && w > 0) {
    const X = (d) => Math.max(0, Math.min(w, x(d.getTime())))
    const xc = created ? X(created) : null
    const xo = opened ? X(opened) : null
    const xn = X(now)
    const xe = g === 'closed' ? (closed ? X(closed) : xo) : xn
    const xd = dl ? X(new Date(dl.getTime() + 0.5 * DAY)) : null
    const bh = BAR[lvl]
    const delay = 0.35 + i * 0.07
    const preEnd = g === 'waiting' ? xn : xo
    const tone = f.rel == null ? 'flat' : f.rel > 0 ? 'up' : 'down'
    track = (
      <svg width={w} height={H} className="hunt-lane-svg" aria-hidden="true" style={{ overflow: 'visible' }}>
        {/* phones: the shared today line would cross the titles, so each lane draws its own short one */}
        <line x1={xn} x2={xn} y1={-3} y2={H + 3} className="hunt-lane-today" />
        {/* before entry: created -> opened (or -> today while waiting) */}
        {xc != null && preEnd != null && preEnd > xc && (
          <motion.line x1={xc} x2={preEnd} y1={CY} y2={CY} className="hunt-lane-pre" initial={still ? false : { opacity: 0 }} animate={{ opacity: play ? 1 : 0 }} transition={{ delay, duration: 0.6, ease: 'easeOut' }} />
        )}
        {xc != null && <motion.circle cx={xc} cy={CY} r="2.6" className="hunt-lane-born" initial={still ? false : { opacity: 0 }} animate={{ opacity: play ? 1 : 0 }} transition={{ delay }} />}
        {/* still to come: to the deadline */}
        {xd != null && xd > (g === 'closed' ? xe : xn) + 2 && (
          <motion.line x1={g === 'closed' ? xe : xn} x2={xd} y1={CY} y2={CY} className={`hunt-lane-left ${g === 'closed' ? 'is-done' : ''}`} initial={still ? false : { opacity: 0 }} animate={{ opacity: play ? 1 : 0 }} transition={{ delay: delay + 0.7, duration: 0.6 }} />
        )}
        {xd != null && (g !== 'closed' || xd > xe + 6) && (
          <motion.g className={`hunt-lane-flag ${g === 'closed' ? 'is-done' : ''}`} initial={still ? false : { opacity: 0, y: -4 }} animate={{ opacity: play ? 1 : 0, y: 0 }} transition={{ delay: delay + 0.9, duration: 0.4 }}>
            <path d={`M${xd} ${CY + 7} V${CY - 9}`} />
            <path d={`M${xd} ${CY - 9} L${xd + 7} ${CY - 6.2} L${xd} ${CY - 3.4} Z`} className="hunt-lane-flag-cloth" />
          </motion.g>
        )}
        {/* held */}
        {xo != null && xe != null && (
          <g className={`hunt-lane-held is-${g}`}>
            <motion.rect x={xo} y={CY - bh / 2} height={bh} rx={bh / 2} className="hunt-lane-bar-glow" initial={still ? false : { width: 0 }} animate={{ width: play ? Math.max(bh, xe - xo) : 0 }} transition={{ delay: delay + 0.25, duration: 1.1, ease: [0.65, 0, 0.35, 1] }} />
            <motion.rect x={xo} y={CY - bh / 2} height={bh} rx={bh / 2} className="hunt-lane-bar" fill={g === 'open' ? fill : undefined} initial={still ? false : { width: 0 }} animate={{ width: play ? Math.max(bh, xe - xo) : 0 }} transition={{ delay: delay + 0.25, duration: 1.1, ease: [0.65, 0, 0.35, 1] }} />
          </g>
        )}
        {/* ends: a live dot today (open), the outcome dot (closed), a waiting ring (waiting) */}
        {g === 'open' && xe != null && (
          <motion.g initial={still ? false : { opacity: 0 }} animate={{ opacity: play ? 1 : 0 }} transition={{ delay: delay + 1.3 }}>
            <circle className="hunt-ping" cx={xe} cy={CY} r="9" />
            <circle cx={xe} cy={CY} r="3.6" className="hunt-lane-live" />
          </motion.g>
        )}
        {g === 'closed' && xe != null && (
          <motion.circle cx={xe} cy={CY} r="4.2" className={`hunt-lane-out is-${tone}`} initial={still ? false : { opacity: 0, scale: 0.4 }} animate={{ opacity: play ? 1 : 0, scale: play ? 1 : 0.4 }} transition={{ delay: delay + 1.3, type: 'spring', stiffness: 400, damping: 18 }} />
        )}
        {g === 'waiting' && (
          <motion.circle cx={xn} cy={CY} r="4.6" className="hunt-lane-wait" initial={still ? false : { opacity: 0 }} animate={{ opacity: play ? 1 : 0 }} transition={{ delay: delay + 0.6 }} />
        )}
      </svg>
    )
  }

  return (
    <li>
      <NavLink to={`/hunt/${t.id}`} className={`hunt-lane is-${g} ${selected ? 'is-selected' : ''}`} aria-label={label}
        onPointerEnter={() => onHot(t.id)} onPointerLeave={() => onHot(null)} onFocus={() => onHot(t.id)} onBlur={() => onHot(null)}>
        <span className="hunt-lane-label">
          <Conviction value={t.proposal?.conviction} word={false} />
          <span className="hunt-lane-title" title={title}>{title}</span>
          {note && <span className="hunt-lane-note">{note}</span>}
        </span>
        <span className="hunt-lane-track">{track}</span>
        <span className="hunt-lane-fig">
          {g === 'waiting' ? (
            <><span className="mono hunt-lane-main">{f.left == null ? '–' : f.left >= 0 ? `${f.left}d left` : 'past deadline'}</span><span className="mono hunt-lane-sub">to {dl ? dayMonth(dl) : '–'}</span></>
          ) : (
            <><Delta value={f.result} kind="pct" digits={1} className="hunt-lane-main" /><span className="hunt-lane-sub"><Delta value={f.rel} kind="pts" size="sm" /></span></>
          )}
        </span>
      </NavLink>
    </li>
  )
})
