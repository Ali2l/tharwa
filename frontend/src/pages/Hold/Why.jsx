import { memo, useId, useMemo, useState } from 'react'
import { motion } from 'motion/react'
import { curveLinearClosed, line } from 'd3-shape'
import { scaleLinear } from 'd3-scale'
import { extent } from 'd3-array'
import { Tile, TileHeader, Pill, EmptyState, Skeleton, Pager, usePager } from '../../components'
import { useInViewOnce, useMeasure, useStill } from '../../hooks/ui.jsx'
import { tok } from '../../design/tokens.js'
import { finiteNumber } from '../../utils/format.js'
import { dayMonth, num, pct } from '../../utils/figures.js'
import { asPct, byRank, flagLabel, hull, median, robustSpan, zoneOf } from './derive.js'

/**
 * Why these stocks: return on equity against 12-month momentum for every candidate (held ones lit and sized by weight),
 * next to the full ranking with its two rules drawn in (top N bought; a held stock kept while within rank K).
 * Hovering either one lights the same stock in both.
 */
export function WhyPair({ hold, rules }) {
  const [hover, setHover] = useState(null)
  const ranking = hold.data?.ranking
  const positions = hold.data?.positions
  const rows = useMemo(() => [...(ranking ?? [])].filter((r) => r?.symbol).sort(byRank), [ranking])
  const weightOf = useMemo(() => Object.fromEntries((positions ?? []).map((p) => [p.symbol, finiteNumber(p.weight_pct)])), [positions])
  if (hold.error && !hold.data) {
    return <Tile order={5} strategy="hold" label="Ranking" span={{ base: 12 }} id="hold-ranking"><EmptyState tone="error" title="Ranking could not load" action={{ label: 'Try again', onClick: hold.refresh }} /></Tile>
  }
  if (!hold.data) {
    return (
      <>
        <Tile order={5} strategy="hold" label="Why these stocks" span={{ base: 12, xl: 5 }}><Skeleton height={520} radius={18} /></Tile>
        <Tile order={6} strategy="hold" label="Ranking" span={{ base: 12, xl: 7 }} id="hold-ranking"><Skeleton height={520} radius={18} /></Tile>
      </>
    )
  }
  if (!rows.length) {
    return (
      <Tile order={5} strategy="hold" label="Ranking" span={{ base: 12 }} id="hold-ranking">
        <TileHeader kicker="Why these stocks" title="Ranking" />
        <EmptyState title="No ranking yet" detail={`Top ${rules.buy} bought · kept to ${rules.keep}`} />
      </Tile>
    )
  }
  return (
    <>
      <Scatter rows={rows} weightOf={weightOf} rules={rules} hover={hover} onHover={setHover} />
      <Ranking rows={rows} rules={rules} hover={hover} onHover={setHover} asOf={hold.data?.ranking_as_of} />
    </>
  )
}

/* ------------------------------------------------------------------ scatter */

const Scatter = memo(function Scatter({ rows, weightOf, rules, hover, onHover }) {
  const [ref, seen] = useInViewOnce()
  const held = rows.filter((r) => r.held), others = rows.filter((r) => !r.held)
  const med = (list, k) => median(list.map((r) => asPct(r[k])))
  const h = hover ? rows.find((r) => r.symbol === hover) : null
  return (
    <Tile order={5} strategy="hold" calm label="Why these stocks" span={{ base: 12, xl: 5 }} className="hold-sc-tile" id="hold-why">
      <TileHeader kicker="Why these stocks" title="Quality and 12-month trend"
        aside={<span className="hold-sc-keys" aria-hidden="true">
          <span><i className="hold-key-held" />Held</span><span><i className="hold-key-buy" />Top {rules.buy}</span><span><i className="hold-key-keep" />To {rules.keep}</span><span><i className="hold-key-out" />Others</span>
        </span>} />
      <div className="hold-sc-body" ref={ref}>
        <Plot rows={rows} weightOf={weightOf} rules={rules} hover={hover} onHover={onHover} play={seen} />
        <div className="hold-sc-read" aria-live="polite">
          {h ? (
            <div className="hold-sc-read-row is-stock">
              <b className="mono">{h.symbol}</b>
              <span className="mono hold-dim">#{h.rank ?? '–'}</span>
              <span>Quality <b className="mono">{asPct(h.roe) == null ? 'missing' : `${num(asPct(h.roe), 1)}%`}</b></span>
              <span>12-month trend <b className="mono">{asPct(h.momentum) == null ? 'missing' : pct(asPct(h.momentum), 1)}</b></span>
              <span className={h.held ? 'hold-ink' : 'hold-dim'}>{h.held ? `held · ${weightOf[h.symbol] == null ? '–' : `${num(weightOf[h.symbol], 2)}%`}` : 'not held'}</span>
            </div>
          ) : (
            <dl className="hold-sc-read-row">
              <div><dt><i className="hold-key-held" />Held · median</dt><dd className="mono">Quality {med(held, 'roe') == null ? '–' : `${num(med(held, 'roe'), 1)}%`} · 12-month trend {pct(med(held, 'momentum'), 1)}</dd></div>
              <div><dt><i className="hold-key-out" />Others · median</dt><dd className="mono">Quality {med(others, 'roe') == null ? '–' : `${num(med(others, 'roe'), 1)}%`} · 12-month trend {pct(med(others, 'momentum'), 1)}</dd></div>
            </dl>
          )}
        </div>
      </div>
    </Tile>
  )
})

// the bands that hold values beyond a robust axis: width of the momentum band, height of the quality band, the gap before each,
// and how far in from the plot edge a pinned dot sits (its value is printed on the inner side)
const BAND_X = 72, BAND_Y = 30, GAP = 10, PIN = 16

function PinBand({ x, y, w, h, label, lx, ly, anchor = 'middle' }) {
  return (
    <g>
      <rect x={x} y={y} width={w} height={h} rx="10" className="hold-sc-band" />
      <text x={lx} y={ly} textAnchor={anchor} className="hold-sc-tick hold-sc-band-label">{label}</text>
    </g>
  )
}

function padded(values) {
  const [lo, hi] = extent(values)
  if (lo == null) return [0, 1]
  const span = hi - lo || Math.abs(hi) || 1
  return [lo - span * 0.08, hi + span * 0.08]
}

function Plot({ rows, weightOf, rules, hover, onHover, play }) {
  const still = useStill()
  const uid = useId().replace(/:/g, '')
  const [ref, { width, height }] = useMeasure()
  const pts = useMemo(() => rows.map((r, i) => ({
    sym: r.symbol, rank: r.rank, i, x: asPct(r.momentum), y: asPct(r.roe), zone: zoneOf(r.rank, rules), held: !!r.held, w: weightOf[r.symbol] ?? null,
  })).filter((p) => p.x != null), [rows, weightOf, rules])
  const lane = pts.filter((p) => p.y == null)
  const M = { l: 50, r: 14, t: 26, b: 34 }
  const laneH = lane.length ? 46 : 0
  const iw = width - M.l - M.r, ih = height - M.t - M.b - laneH
  const ok = width > 0 && ih > 60 && pts.length > 0
  const colors = { hold: tok('--hold'), ink: tok('--hold-ink'), white: tok('--ink'), dim: tok('--ink-3') }

  let body = null
  if (ok) {
    // A few extreme values (real momentum reaches +600% while most stocks sit between -50% and +100%) would squeeze every other
    // dot into a corner. The axis then covers the robust span and the extremes sit in a band at its edge, each with its value
    // printed beside it: nothing is hidden or moved inside the scale. Without extremes the scales are exactly as before.
    const xr = robustSpan(pts.map((p) => p.x))
    const xs = scaleLinear().domain(padded(xr?.broken ? [xr.lo, xr.hi] : pts.map((p) => p.x))).nice(5)
    const [xd0, xd1] = xs.domain()
    const xHi = !!xr?.broken && pts.some((p) => p.x > xd1), xLo = !!xr?.broken && pts.some((p) => p.x < xd0)
    const xa = xLo ? BAND_X + GAP : 0, xb = iw - (xHi ? BAND_X + GAP : 0)
    xs.range([xa, xb])
    const withY = pts.filter((p) => p.y != null)
    const yr = robustSpan(withY.map((p) => p.y))
    const ys = scaleLinear().domain(padded(yr?.broken ? [yr.lo, yr.hi] : withY.map((p) => p.y))).nice(5)
    const [yd0, yd1] = ys.domain()
    const yHi = !!yr?.broken && withY.some((p) => p.y > yd1), yLo = !!yr?.broken && withY.some((p) => p.y < yd0)
    const ya = yHi ? BAND_Y + GAP : 0, yb = ih - (yLo ? BAND_Y + GAP : 0)
    ys.range([yb, ya])
    const laneY = ih + laneH / 2 + 2
    const xOf = (v) => (v > xd1 ? iw - PIN : v < xd0 ? PIN : xs(v))
    const yOf = (v) => (v > yd1 ? BAND_Y / 2 : v < yd0 ? ih - BAND_Y / 2 : ys(v))
    const at = (p) => [M.l + xOf(p.x), M.t + (p.y == null ? laneY : yOf(p.y))]
    const rOf = (p) => (p.held ? 3.6 + Math.sqrt(Math.max(0, p.w ?? 4)) * 2.3 : p.zone === 'buy' ? 5 : p.zone === 'keep' ? 4.2 : 3)
    const placed = pts.map((p) => ({ ...p, xy: at(p), r: rOf(p), pinX: p.x > xd1 ? 1 : p.x < xd0 ? -1 : 0, pinY: p.y == null ? 0 : p.y > yd1 ? 1 : p.y < yd0 ? -1 : 0 }))
    const pinned = placed.filter((p) => p.pinX || p.pinY)
    const inX = (v) => v != null && v >= xd0 && v <= xd1, inY = (v) => v != null && v >= yd0 && v <= yd1
    // the "no ROE" lane has no vertical meaning: stocks that would sit on top of each other are spread up and down
    const inLane = placed.filter((p) => p.y == null).sort((a, b) => a.xy[0] - b.xy[0])
    let prevX = -Infinity, side = 0
    for (const p of inLane) {
      side = p.xy[0] - prevX < 2 * p.r ? (side <= 0 ? 1 : -1) : 0
      if (side) p.xy = [p.xy[0], M.t + laneY + side * 8]
      if (side === 1) { const q = inLane[inLane.indexOf(p) - 1]; q.xy = [q.xy[0], M.t + laneY - 8] }
      prevX = p.xy[0]
    }
    const medOf = (held, k) => median(pts.filter((p) => p.held === held).map((p) => p[k]))
    const rug = [
      { held: true, x: medOf(true, 'x'), y: medOf(true, 'y') },
      { held: false, x: medOf(false, 'x'), y: medOf(false, 'y') },
    ]
    const heldXY = placed.filter((p) => p.held && p.y != null && !p.pinX && !p.pinY).map((p) => p.xy) // the area held stocks span on the scale (pinned extremes sit outside it)
    const hullPts = hull(heldXY)
    const hullD = hullPts.length >= 3 ? line().curve(curveLinearClosed)(hullPts) : null
    const hov = hover ? placed.find((p) => p.sym === hover) : null
    // draw order: others underneath, held on top, hovered last
    const order = [...placed].sort((a, b) => (a.held - b.held) || ((b.rank ?? 999) - (a.rank ?? 999)))
    const move = (e) => {
      const b = e.currentTarget.getBoundingClientRect()
      const mx = e.clientX - b.left, my = e.clientY - b.top
      let best = null, bd = 26 * 26
      for (const p of placed) { const d = (p.xy[0] - mx) ** 2 + (p.xy[1] - my) ** 2; if (d < bd) { bd = d; best = p } }
      onHover(best?.sym ?? null)
    }
    // a band's own label marks where it starts, so the scale's tick on that edge is left out (no "+150% > +150%")
    const xt = xs.ticks(5).filter((t) => !(xHi && t === xd1) && !(xLo && t === xd0))
    const yt = ys.ticks(5).filter((t) => !(yHi && t === yd1) && !(yLo && t === yd0))
    body = (
      <svg width={width} height={height} role="img" aria-label={`Quality (profit on the owners’ money) against the 12-month trend for ${pts.length} stocks; held stocks are larger and lit`}
        onPointerMove={move} onPointerLeave={() => onHover(null)}>
        <defs>
          <radialGradient id={`${uid}-dot`} cx="35%" cy="30%" r="75%"><stop offset="0" stopColor={colors.white} /><stop offset="0.35" stopColor={colors.ink} /><stop offset="1" stopColor={colors.hold} /></radialGradient>
          <filter id={`${uid}-glow`} x="-100%" y="-100%" width="300%" height="300%"><feGaussianBlur stdDeviation="5" /></filter>
          <filter id={`${uid}-hull`} x="-20%" y="-20%" width="140%" height="140%"><feGaussianBlur stdDeviation="14" /></filter>
        </defs>
        {/* grid */}
        <motion.g initial={still ? false : { opacity: 0 }} animate={{ opacity: play ? 1 : 0 }} transition={{ duration: 0.8 }}>
          {yt.map((t) => <line key={`y${t}`} x1={M.l + xa} x2={M.l + xb} y1={M.t + ys(t)} y2={M.t + ys(t)} className="hold-sc-grid" />)}
          {xt.map((t) => <line key={`x${t}`} x1={M.l + xs(t)} x2={M.l + xs(t)} y1={M.t + ya} y2={M.t + yb} className="hold-sc-grid" />)}
          {yt.map((t) => <text key={`yl${t}`} x={M.l - 12} y={M.t + ys(t) + 4} textAnchor="end" className="hold-sc-tick">{num(t, 0)}%</text>)}
          {xt.map((t) => <text key={`xl${t}`} x={M.l + xs(t)} y={height - 10} textAnchor="middle" className="hold-sc-tick">{pct(t, 0)}</text>)}
          {/* the bands that hold the extremes: dashed like the "no data" lane, labelled with where they start */}
          {xHi && <PinBand x={M.l + iw - BAND_X} y={M.t} w={BAND_X} h={ih} label={`> ${pct(xd1, 0)}`} lx={M.l + iw - BAND_X / 2} ly={height - 10} />}
          {xLo && <PinBand x={M.l} y={M.t} w={BAND_X} h={ih} label={`< ${pct(xd0, 0)}`} lx={M.l + BAND_X / 2} ly={height - 10} />}
          {yHi && <PinBand x={M.l} y={M.t} w={iw} h={BAND_Y} label={`> ${num(yd1, 0)}%`} lx={M.l - 12} ly={M.t + BAND_Y / 2 + 4} anchor="end" />}
          {yLo && <PinBand x={M.l} y={M.t + ih - BAND_Y} w={iw} h={BAND_Y} label={`< ${num(yd0, 0)}%`} lx={M.l - 12} ly={M.t + ih - BAND_Y / 2 + 4} anchor="end" />}
          <text x={M.l} y={14} className="hold-sc-axis">Quality ↑</text>
          <text x={M.l + xb} y={M.t + yb - 8} textAnchor="end" className="hold-sc-axis">12-month trend →</text>
          {lane.length > 0 && (
            <g>
              <rect x={M.l} y={M.t + ih + 4} width={iw} height={laneH - 4} rx="10" className="hold-sc-lane" />
              <text x={M.l - 12} y={M.t + laneY + 4} textAnchor="end" className="hold-sc-tick">no data</text>
            </g>
          )}
        </motion.g>
        {/* medians on both axes: held (cobalt) and the rest (grey) */}
        <motion.g initial={still ? false : { opacity: 0 }} animate={{ opacity: play ? 1 : 0 }} transition={{ delay: 1.4, duration: 0.8 }}>
          {rug.map((m) => (
            <g key={m.held ? 'h' : 'o'} className={m.held ? 'hold-sc-rug is-held' : 'hold-sc-rug'}>
              {inX(m.x) && <path d={`M${M.l + xs(m.x)},${M.t + ih + laneH} l-5,8 h10 z`} />}
              {inY(m.y) && <path d={`M${M.l},${M.t + ys(m.y)} l-8,-5 v10 z`} />}
            </g>
          ))}
        </motion.g>
        {/* the value of every pinned extreme, next to its dot */}
        {pinned.length > 0 && (
          <motion.g pointerEvents="none" initial={still ? false : { opacity: 0 }} animate={{ opacity: play ? 1 : 0 }} transition={{ delay: 1.6, duration: 0.6 }}>
            {pinned.map((p) => {
              const text = p.pinX ? pct(p.x, 0) : `${num(p.y, 0)}%`
              const right = p.pinX === 1 || (!p.pinX && p.xy[0] > M.l + iw / 2)
              return <text key={`pin-${p.sym}`} x={right ? p.xy[0] - p.r - 6 : p.xy[0] + p.r + 6} y={p.xy[1] + 4} textAnchor={right ? 'end' : 'start'} className={`hold-sc-pin ${p.held ? 'is-held' : ''}`}>{text}</text>
            })}
          </motion.g>
        )}
        {/* the area the held stocks span */}
        {hullD && (
          <motion.g initial={still ? false : { opacity: 0 }} animate={{ opacity: play ? 1 : 0 }} transition={{ delay: 1.1, duration: 1.2 }}>
            <path d={hullD} fill={colors.hold} fillOpacity="0.35" stroke={colors.hold} strokeOpacity="0.35" strokeWidth="30" strokeLinejoin="round" filter={`url(#${uid}-hull)`} />
            <path d={hullD} fill={colors.hold} fillOpacity="0.07" stroke={colors.hold} strokeOpacity="0.1" strokeWidth="26" strokeLinejoin="round" />
            <path d={hullD} fill="none" stroke={colors.ink} strokeOpacity="0.55" strokeWidth="1.2" strokeDasharray="3 5" strokeLinejoin="round" />
          </motion.g>
        )}
        {/* dots */}
        {order.map((p) => {
          const on = hov?.sym === p.sym
          const dim = hov && !on
          const delay = 0.25 + (finiteNumber(p.rank) ?? 60) * 0.018
          return (
            <motion.g key={p.sym} style={{ transformBox: 'fill-box', transformOrigin: 'center' }}
              initial={still ? false : { opacity: 0, scale: 0.2 }} animate={{ opacity: play ? (dim ? 0.45 : 1) : 0, scale: play ? 1 : 0.2 }}
              transition={{ opacity: { duration: dim || on ? 0.15 : 0.5, delay: dim || on ? 0 : delay }, scale: { type: 'spring', stiffness: 260, damping: 18, delay } }}>
              {p.held ? (
                <>
                  <circle cx={p.xy[0]} cy={p.xy[1]} r={p.r + 2} fill={colors.hold} opacity="0.55" filter={`url(#${uid}-glow)`} />
                  <circle cx={p.xy[0]} cy={p.xy[1]} r={p.r} fill={`url(#${uid}-dot)`} stroke={p.y == null ? colors.white : 'none'} strokeDasharray={p.y == null ? '2 2' : undefined} />
                </>
              ) : p.zone === 'buy' ? <circle cx={p.xy[0]} cy={p.xy[1]} r={p.r} fill="none" stroke={colors.ink} strokeWidth="1.6" />
                : p.zone === 'keep' ? <circle cx={p.xy[0]} cy={p.xy[1]} r={p.r} fill="none" stroke={colors.hold} strokeWidth="1.4" strokeDasharray="2 2" />
                : <circle cx={p.xy[0]} cy={p.xy[1]} r={p.r} fill={colors.dim} opacity="0.55" />}
            </motion.g>
          )
        })}
        {hov && (
          <g pointerEvents="none">
            <circle cx={hov.xy[0]} cy={hov.xy[1]} r={hov.r + 5} fill="none" stroke={colors.white} strokeWidth="1.5" />
            <HoverTag x={hov.xy[0]} y={hov.xy[1]} r={hov.r} text={`${hov.sym} #${hov.rank ?? '–'}`} width={width} />
          </g>
        )}
      </svg>
    )
  }
  return <div ref={ref} className="hold-sc-plot">{body}</div>
}

function HoverTag({ x, y, r, text, width }) {
  const w = text.length * 7.4 + 16
  const left = x + r + 10 + w > width ? x - r - 10 - w : x + r + 10
  return (
    <g>
      <rect x={left} y={y - 12} width={w} height={24} rx="7" className="hold-sc-tag" />
      <text x={left + 8} y={y + 4} className="hold-sc-tag-text">{text}</text>
    </g>
  )
}

/* ------------------------------------------------------------------ ranking */

const Ranking = memo(function Ranking({ rows, rules, hover, onHover, asOf }) {
  const [viewRef, seen] = useInViewOnce()
  const [ref, { width }] = useMeasure()
  const still = useStill()
  const pager = usePager('hold-ranking', rows.length)
  // few rows on a page: fewer columns, so every column still has a body (five rows a column at least)
  const cols = Math.min(width >= 880 ? 4 : width >= 600 ? 3 : width >= 400 ? 2 : 1, Math.max(1, Math.ceil((pager.end - pager.start) / 5)))
  // bar scales: the largest value, or the robust top when a few extremes (+600% momentum) would shrink every other bar to a sliver;
  // a value past it fills its bar and gets a bright end (its number is printed beside it)
  const scaleTop = (k) => { const v = rows.map((r) => asPct(r[k])); const s = robustSpan(v); return Math.max(1e-9, s?.broken ? s.hi : Math.max(...v.map((n) => n ?? 0))) }
  const maxRoe = scaleTop('roe')
  const maxMom = scaleTop('momentum')
  const heldCount = rows.filter((r) => r.held).length
  const columns = useMemo(() => {
    // rows in rank order with the two rule lines dropped in where the zone changes
    const items = []
    rows.forEach((r, i) => {
      if (i < pager.start || i >= pager.end) return // the page shown; the rules below still look at the real neighbour
      const z = zoneOf(r.rank, rules)
      items.push({ kind: 'row', r, z, i: i - pager.start })
      const next = rows[i + 1]
      const nz = next ? zoneOf(next.rank, rules) : null
      if (z === 'buy' && nz !== 'buy') items.push({ kind: 'rule', id: 'buy', text: `Top ${rules.buy} · bought` })
      if ((z === 'buy' || z === 'keep') && nz !== 'buy' && nz !== 'keep' && (z === 'keep' || nz != null)) items.push({ kind: 'rule', id: 'keep', text: `To ${rules.keep} · kept while held` })
    })
    const size = Math.ceil(items.length / cols)
    const out = Array.from({ length: cols }, (_, c) => items.slice(c * size, (c + 1) * size)).filter((c) => c.length)
    // a rule never opens a column: it belongs under the rows it closes
    for (let c = 1; c < out.length; c++) while (out[c][0]?.kind === 'rule') out[c - 1].push(out[c].shift())
    return out
  }, [rows, rules, cols, pager.start, pager.end])
  return (
    <Tile order={6} strategy="hold" calm label="Ranking" span={{ base: 12, xl: 7 }} className="hold-rk-tile" id="hold-ranking">
      <TileHeader kicker={asOf ? `Ranking · as of ${dayMonth(asOf)}` : 'Ranking'} title={`${rows.length} largest halal stocks`}
        aside={<><Pill tone="hold" dot>{heldCount} held</Pill><Pill tone="neutral">Top {rules.buy} bought</Pill><Pill tone="neutral">Kept to {rules.keep}</Pill></>} />
      <div ref={viewRef} className="hold-rk-view">
        <div ref={ref} className={`hold-rk ${seen && !still ? 'is-play' : ''} ${still ? 'is-still' : ''}`} style={{ '--cols': cols }}>
          {columns.map((col, c) => (
            <ol key={c} className="hold-rk-col" aria-label={`Ranks ${col.find((x) => x.kind === 'row')?.r.rank ?? ''} to ${[...col].reverse().find((x) => x.kind === 'row')?.r.rank ?? ''}`}>
              <li className="hold-rk-head" aria-hidden="true"><span>Rank</span><span /><span>Stock</span><span className="is-r">Quality</span><span className="is-r">12-month trend</span></li>
              {col.map((it) => it.kind === 'rule' ? (
                <li key={`rule-${it.id}`} className={`hold-rk-rule is-${it.id}`}><span className="hold-rk-rule-tag">↑ {it.text}</span></li>
              ) : (
                <RankRow key={it.r.symbol} r={it.r} z={it.z} i={it.i} on={hover === it.r.symbol} onHover={onHover} maxRoe={maxRoe} maxMom={maxMom} />
              ))}
            </ol>
          ))}
        </div>
      </div>
      <Pager pager={pager} label="stocks" />
    </Tile>
  )
})

function RankRow({ r, z, i, on, onHover, maxRoe, maxMom }) {
  const roe = asPct(r.roe), mom = asPct(r.momentum)
  const flags = r.flags ?? []
  return (
    <li className={`hold-rk-row is-${z} ${r.held ? 'is-held' : ''} ${on ? 'is-on' : ''}`} style={{ '--i': i }}
      onPointerEnter={() => onHover(r.symbol)} onPointerLeave={() => onHover(null)}
      aria-label={`Rank ${r.rank ?? 'none'}, ${r.symbol}, ${r.held ? 'held' : 'not held'}, quality ${roe == null ? 'missing' : `${num(roe, 1)}%`}, 12-month trend ${mom == null ? 'missing' : pct(mom, 1)}`}>
      <span className="hold-rk-rank mono">{r.rank ?? '–'}</span>
      <span className="hold-rk-dot" aria-hidden="true" />
      <span className="hold-rk-sym mono">{r.symbol}</span>
      <span className={`hold-rk-num mono ${roe > maxRoe ? 'is-over' : ''}`} style={{ '--w': roe == null ? 0 : Math.min(1, Math.max(0, roe) / maxRoe) }} title={flags.includes('no_roe') ? flagLabel('no_roe') : undefined}>
        {roe == null ? <span className="warn">–</span> : `${num(roe, 1)}%`}
      </span>
      <span className={`hold-rk-num mono ${mom > maxMom ? 'is-over' : ''}`} style={{ '--w': mom == null ? 0 : Math.min(1, Math.max(0, mom) / maxMom) }} title={flags.includes('no_momentum') ? flagLabel('no_momentum') : undefined}>
        {mom == null ? <span className="warn">–</span> : pct(mom, 1)}
      </span>
    </li>
  )
}
