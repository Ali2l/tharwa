import { memo, useEffect, useMemo, useRef } from 'react'
import { AreaSeries, BaselineSeries, ColorType, CrosshairMode, LastPriceAnimationMode, LineSeries, LineStyle, createChart, createSeriesMarkers, createTextWatermark } from 'lightweight-charts'
import { useStill } from '../hooks/ui.jsx'
import { alpha, tok } from '../design/tokens.js'
import { dayMonth, hhmm, localDay, stamp } from '../utils/figures.js'
import { EmptyState } from './Controls.jsx'
import './ProChart.css'

const FONT = '"Geist Mono", ui-monospace, monospace'
const CLEAR = 'rgba(0,0,0,0)'
const DEFAULT_RANGES = [{ value: '1W', days: 7 }, { value: '1M', days: 30 }, { value: '3M', days: null }]
const DAY = 86_400_000

/* Rows are dated ({ date: 'YYYY-MM-DD' }, daily history) or time-stamped ({ time: UTC seconds, at, date }, the intraday series from
   `valueSeries`). The x of a row is its `time` when it has one, else its `date`; one chart holds one kind (it is rebuilt if the kind changes). */
const timeOf = (r) => r.time ?? r.date
const isTimed = (rows) => typeof rows?.[0]?.time === 'number'
const msOf = (r) => (typeof r.time === 'number' ? r.time * 1000 : new Date(r.date + 'T00:00:00Z').getTime())
const fromSec = (t) => new Date(t * 1000)
// axis ticks and the crosshair label of a time-stamped chart, in the viewer's local time (Lightweight Charts would print UTC)
const TICK = { YEAR: 0, MONTH: 1, DAY: 2, TIME: 3, SECONDS: 4 }
function localTick(t, type) {
  if (typeof t !== 'number') return null
  const d = fromSec(t)
  if (type === TICK.YEAR) return String(d.getFullYear())
  if (type === TICK.MONTH || type === TICK.DAY) return localDay(d)
  const clock = hhmm(d, undefined, type === TICK.SECONDS)
  return clock === '00:00' ? localDay(d) : clock
}
const localCrosshair = (t) => (typeof t === 'number' ? stamp(fromSec(t)) : String(t))
/* A dated chart with few rows (a young daily history) has no month tick, so the axis would print bare day numbers ('25', '26'):
   its day ticks read '25 Nov' instead. Longer histories keep the library's own ticks (null falls back to them). */
const SHORT_DATED = 31
// fewer rows than this are spread across the pane by hand (see applyView); longer series keep fitContent and the approved look
const SHORT_ROWS = 30
function datedTick(t, type, count) {
  if (count > SHORT_DATED || type !== TICK.DAY) return null
  if (typeof t === 'string') return dayMonth(t)
  if (t && typeof t === 'object' && t.year) return dayMonth(`${t.year}-${String(t.month).padStart(2, '0')}-${String(t.day).padStart(2, '0')}`)
  return null
}
/* Empty room right of the last point, in bars. Four bars on a long series (as approved); a short one gets a share of its length, so two
   or three rows fill the pane instead of a fifth of it. A time-stamped chart keeps at least ~26 px, so the last axis label
   (centred on the last bar, e.g. '26 Nov') is never cut by the pane's edge on a phone. */
function rightPad(n, width, timed) {
  const share = Math.min(4, Math.max(0.6, n * 0.045))
  if (!timed || !(width > 60)) return share
  return Math.max(share, (26 * n) / (width - 26))
}
/** A marker's x on a time-stamped chart: a number or `at` snaps to the first row at or after it; a calendar date to that date's first row. */
function markerTime(m, rows) {
  const want = typeof m.time === 'number' ? m.time : m.at ? Math.floor(new Date(m.at).getTime() / 1000) : null
  if (want != null && Number.isFinite(want)) return (rows.find((r) => r.time >= want) ?? rows.at(-1))?.time ?? null
  return rows.find((r) => r.date === m.time)?.time ?? null
}

/* Series primitive: paints a blurred copy of the line underneath it (the neon glow) and a dot on its last point.
   Points are placed by DATE (not by index), and the path breaks at every missing day, so the glow always sits exactly on
   the line and never bridges a gap. `limit` is how many rows the draw-in has revealed so far. */
class GlowLine {
  constructor(key, color, getRows, level = 'soft', dot = true) {
    this.key = key; this.color = color; this.getRows = getRows; this.level = level; this.dot = dot; this.limit = Infinity; this.p = null
    this.view = { zOrder: () => 'bottom', renderer: () => ({ draw: () => {}, drawBackground: (target) => this.paint(target) }) }
  }
  attached(p) { this.p = p }
  detached() { this.p = null }
  set(level) { if (level !== this.level) { this.level = level; this.p?.requestUpdate() } }
  paneViews() { return [this.view] }
  paint(target) {
    const p = this.p
    if (!p || this.level === 'off' || !p.series.options().visible) return
    const rows = this.getRows(), ts = p.chart.timeScale()
    const strong = this.level === 'strong'
    const blur = strong ? 12 : 6, a = strong ? 0.9 : 0.45, width = strong ? 3 : 2
    target.useMediaCoordinateSpace(({ context: ctx }) => {
      ctx.save(); ctx.beginPath()
      let open = false, last = null
      const n = Math.min(rows.length, this.limit)
      for (let i = 0; i < n; i++) {
        const v = rows[i][this.key]
        if (v == null) { open = false; continue }
        const x = ts.timeToCoordinate(timeOf(rows[i])), y = p.series.priceToCoordinate(v)
        if (x == null || y == null) { open = false; continue }
        if (open) ctx.lineTo(x, y); else { ctx.moveTo(x, y); open = true }
        last = [x, y]
      }
      ctx.lineJoin = 'round'; ctx.lineCap = 'round'; ctx.strokeStyle = alpha(this.color, a); ctx.lineWidth = width
      ctx.shadowColor = this.color; ctx.shadowBlur = blur; ctx.stroke()
      ctx.globalAlpha = 0.6; ctx.shadowBlur = blur * 2.2; ctx.stroke()
      if (this.dot && last && n >= rows.length) { ctx.globalAlpha = 1; ctx.shadowBlur = 8; ctx.fillStyle = '#fff'; ctx.beginPath(); ctx.arc(last[0], last[1], 3.2, 0, Math.PI * 2); ctx.fill() }
      ctx.restore()
    })
  }
}

const lowerStyles = () => {
  const down = tok('--down'), up = tok('--up')
  return {
    down: { topLineColor: CLEAR, topFillColor1: CLEAR, topFillColor2: CLEAR, bottomLineColor: down, bottomFillColor1: alpha(down, 0.06), bottomFillColor2: alpha(down, 0.36) },
    both: { topLineColor: up, topFillColor1: alpha(up, 0.3), topFillColor2: alpha(up, 0.04), bottomLineColor: down, bottomFillColor1: alpha(down, 0.04), bottomFillColor2: alpha(down, 0.3) },
  }
}

/* rows -> series data. A missing value is a whitespace point. The last real point before a gap is drawn transparent: the segment that
   would bridge the gap starts there, so it is invisible and the missing day shows honestly. */
function buildData(rows, key, kind) {
  return rows.map((r, i) => {
    const v = r[key]
    if (v == null) return { time: timeOf(r) }
    const pt = { time: timeOf(r), value: v }
    const bridges = rows[i + 1] && rows[i + 1][key] == null && rows.slice(i + 1).some((x) => x[key] != null)
    if (bridges) {
      if (kind === 'area') { pt.lineColor = CLEAR; pt.topColor = CLEAR; pt.bottomColor = CLEAR }
      else if (kind === 'baseline') Object.assign(pt, { topLineColor: CLEAR, bottomLineColor: CLEAR, topFillColor1: CLEAR, topFillColor2: CLEAR, bottomFillColor1: CLEAR, bottomFillColor2: CLEAR })
      else pt.color = CLEAR
    }
    return pt
  })
}
const signature = (rows, keys) => rows.length + '|' + rows.map((r) => timeOf(r) + keys.map((k) => r[k] ?? '').join(',')).join(';')

/** Number of trailing rows inside the last `days` days (null days = all rows). */
function rowsInRange(rows, days) {
  if (days == null) return rows.length
  const end = msOf(rows.at(-1))
  let n = 0
  for (let i = rows.length - 1; i >= 0; i--) { if (end - msOf(rows[i]) <= days * DAY) n++; else break }
  return Math.max(2, n)
}

function ProChartInner({ rows, series, lower, range = '3M', ranges = DEFAULT_RANGES, hidden = {}, focus = null, baseline, play = true, onHover, height = 460, format, label = 'Performance chart with crosshair', markers }) {
  const host = useRef(null)
  const api = useRef(null)
  const still = useStill()
  const latest = useRef({})
  const seriesKey = series.map((s) => s.key).join('|')
  const timed = isTimed(rows)
  const keys = [...series.map((s) => s.key), ...(lower ? [lower.key] : [])]
  const sig = useMemo(() => signature(rows, keys), [rows, keys.join('|')]) // eslint-disable-line react-hooks/exhaustive-deps
  latest.current = { rows, series, lower, range, ranges, hidden, focus, baseline, onHover, format, markers }

  // Re-apply everything the owner chose (range, hidden lines, focused line). Runs after creation, after every data update, and on change.
  const applyView = () => {
    const a = api.current
    if (!a) return
    const { rows: R, series: S, range: rg, ranges: rgs, hidden: hid, focus: foc } = latest.current
    const N = R.length
    const days = (rgs.find((x) => x.value === rg) ?? rgs.at(-1))?.days ?? null
    const n = rowsInRange(R, days)
    const ts = a.chart.timeScale()
    const w = ts.width()
    if (n >= N && N < SHORT_ROWS && w > 120) {
      // a short history (a few daily closes): its points spread across the pane, with room at both ends for the first and last
      // axis labels, instead of half a (very wide) bar of empty space on the left and four on the right.
      // The library centres bar i at (i - from + 0.5) * spacing, spacing = width / (to - from + 1), and keeps `from` at 0 or more.
      const L = 36, Rt = 44
      let s = (w - L - Rt) / Math.max(1, N - 1)
      let from = 0.5 - L / s
      if (from < 0) { from = 0; s = (w - Rt) / (N - 0.5) }
      ts.setVisibleLogicalRange({ from, to: from + w / s - 1 })
    } else if (n >= N) {
      const pad = rightPad(N, w, isTimed(R))
      if (a.pad !== pad) { ts.applyOptions({ rightOffset: pad }); a.pad = pad }
      ts.fitContent()
    } else ts.setVisibleLogicalRange({ from: N - n - 0.2, to: N - 1 + 1.5 })
    for (const s of S) {
      const on = foc === s.key
      const dim = foc != null && !on && s.kind !== 'area'
      if (s.kind === 'area') {
        const off = foc != null && !on
        a.sMap[s.key].applyOptions({ visible: !hid[s.key], lineColor: off ? alpha(s.color, 0.4) : s.color, topColor: alpha(s.color, off ? 0.06 : 0.3) })
        a.glow[s.key]?.set(off ? 'off' : on ? 'strong' : 'soft')
      } else {
        a.sMap[s.key].applyOptions({ visible: !hid[s.key], color: dim ? alpha(s.color, 0.18) : s.dashed ? s.color : alpha(s.color, foc == null ? 0.9 : 1), lineWidth: s.dashed ? 1 : on ? 3 : 2 })
        a.glow[s.key]?.set(s.dashed || dim ? 'off' : on ? 'strong' : 'soft')
      }
    }
    for (const g of Object.values(a.glow)) g.p?.requestUpdate()
  }
  const applyMarkers = () => {
    const a = api.current
    if (!a) return
    const R = latest.current.rows
    const m = (latest.current.markers ?? []).map((x) => (isTimed(R) ? { ...x, time: markerTime(x, R) } : x)).filter((x) => x.time != null)
    const target = a.sMap[latest.current.series.find((s) => s.kind === 'area')?.key ?? latest.current.series[0].key]
    const list = m.map((x) => ({ time: x.time, position: x.kind === 'sell' ? 'aboveBar' : 'belowBar', shape: x.kind === 'sell' ? 'arrowDown' : 'arrowUp', color: x.kind === 'sell' ? tok('--down') : tok('--up'), text: x.text ?? '' }))
    if (!a.markers) a.markers = createSeriesMarkers(target, list)
    else a.markers.setMarkers(list)
  }

  // Create the chart once per mount (and only again if the pane layout or series list changes). Polling never rebuilds it.
  useEffect(() => {
    const el = host.current
    if (!el || !play) return
    const { series: S, lower: LW } = latest.current
    const ink3 = tok('--ink-3'), accent = tok('--accent'), crossLine = tok('--crosshair')
    const getRows = () => latest.current.rows
    const chart = createChart(el, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: CLEAR }, textColor: ink3, fontFamily: FONT, fontSize: 11, attributionLogo: false,
        panes: { separatorColor: tok('--chart-sep'), separatorHoverColor: alpha(accent, 0.18), enableResize: false } },
      grid: { vertLines: { visible: false }, horzLines: { color: tok('--grid-line'), style: LineStyle.Dotted } },
      crosshair: { mode: CrosshairMode.Magnet,
        vertLine: { color: crossLine, width: 1, style: LineStyle.Solid, labelBackgroundColor: accent },
        horzLine: { color: tok('--crosshair-soft'), width: 1, style: LineStyle.Dashed, labelBackgroundColor: accent } },
      // entireTextOnly: a top or bottom scale label that would be cut by the pane's edge is left out (a real intraday '103.50' was half
      // clipped). Time-stamped and short series only: the approved long daily charts keep their own labels (their top '120.00' included)
      rightPriceScale: { borderVisible: false, scaleMargins: { top: 0.1, bottom: 0.08 }, minimumWidth: 56, entireTextOnly: timed || getRows().length < SHORT_ROWS },
      timeScale: { borderColor: tok('--chart-sep'), rightOffset: rightPad(getRows().length, 0, timed), timeVisible: timed, secondsVisible: false, fixLeftEdge: true, lockVisibleTimeRangeOnResize: true,
        tickMarkFormatter: timed ? localTick : (t, type) => datedTick(t, type, latest.current.rows.length) },
      handleScroll: { mouseWheel: false, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
      handleScale: { mouseWheel: false, pinch: true, axisPressedMouseMove: false, axisDoubleClickReset: true },
      kineticScroll: { mouse: false, touch: true },
      localization: { priceFormatter: (p) => (latest.current.format ? latest.current.format(p) : p.toFixed(2)), ...(timed ? { timeFormatter: localCrosshair } : {}) },
    })
    // fixed price range while drawing in, so the scale does not jump as the line grows
    const span = () => {
      let lo = Infinity, hi = -Infinity
      for (const s of getRows()) for (const k of keys) { const v = s[k]; if (v != null && S.some((x) => x.key === k)) { lo = Math.min(lo, v); hi = Math.max(hi, v) } }
      return { lo, hi }
    }
    const { lo, hi } = span()
    const fixed = () => ({ priceRange: { minValue: lo, maxValue: hi } })

    const sMap = {}, glow = {}
    for (const s of S) {
      const area = s.kind === 'area'
      sMap[s.key] = area
        ? chart.addSeries(AreaSeries, { lineColor: s.color, topColor: alpha(s.color, 0.34), bottomColor: alpha(s.color, 0), lineWidth: 3, title: '',
            lastPriceAnimation: still ? LastPriceAnimationMode.Disabled : LastPriceAnimationMode.Continuous,
            priceLineColor: alpha(s.color, 0.6), priceLineStyle: LineStyle.Dotted, crosshairMarkerRadius: 5,
            crosshairMarkerBorderColor: '#fff', crosshairMarkerBorderWidth: 2, crosshairMarkerBackgroundColor: s.color, autoscaleInfoProvider: fixed })
        : chart.addSeries(LineSeries, { color: s.color, lineWidth: s.dashed ? 1 : 2, lineStyle: s.lineStyle === 'dotted' ? LineStyle.Dotted : s.dashed ? LineStyle.Dashed : LineStyle.Solid,
            priceLineVisible: false, lastValueVisible: !s.dashed, crosshairMarkerRadius: 3, crosshairMarkerBorderColor: tok('--bg'), autoscaleInfoProvider: fixed })
      if (!s.dashed) { glow[s.key] = new GlowLine(s.key, s.color, getRows, 'soft', !area); sMap[s.key].attachPrimitive(glow[s.key]) }
    }
    const { baseline: BL } = latest.current
    if (BL != null) sMap[S.find((s) => s.kind === 'area')?.key ?? S[0].key].createPriceLine({ price: BL, color: tok('--chart-ref'), lineWidth: 1, lineStyle: LineStyle.SparseDotted, axisLabelVisible: false, title: '' })

    let lowerSeries = null, lowerMark = null
    const markText = (l) => ({ lines: [{ text: l.label, color: alpha(tok('--ink-2'), 0.85), fontSize: 11, fontFamily: FONT, lineHeight: 22 }] })
    if (LW) {
      lowerSeries = chart.addSeries(BaselineSeries, { baseValue: { type: 'price', price: 0 }, lineWidth: 1, priceLineVisible: false, lastValueVisible: true,
        priceFormat: { type: 'custom', formatter: (p) => p.toFixed(2), minMove: 0.01 }, ...lowerStyles()[LW.style] }, 1)
      const panes = chart.panes()
      panes[0].setStretchFactor(3.1); panes[1].setStretchFactor(1)
      chart.priceScale('right', 1).applyOptions({ scaleMargins: { top: 0.2, bottom: 0.08 }, borderVisible: false })
      lowerMark = createTextWatermark(panes[1], { horzAlign: 'left', vertAlign: 'top', ...markText(LW) })
    }
    const state = { chart, sMap, glow, lowerSeries, lowerMark, markText, done: false }
    api.current = state
    // the right and left room of a short or time-stamped series depends on the pane's width, known only once it is laid out
    chart.timeScale().subscribeSizeChange(() => { const R = latest.current.rows; if (R.length < SHORT_ROWS || isTimed(R)) applyView() })

    chart.subscribeCrosshairMove((p) => {
      const R = latest.current.rows
      if (p.time == null || p.point == null) { latest.current.onHover?.(null); return }
      const row = R.find((r) => timeOf(r) === p.time) ?? R[Math.max(0, Math.min(R.length - 1, Math.round(p.logical ?? 0)))]
      latest.current.onHover?.(row)
    })

    const setUpTo = (k) => {
      const R = getRows(), blank = R.map((r) => ({ time: timeOf(r) }))
      for (const s of latest.current.series) sMap[s.key].setData([...buildData(R, s.key, s.kind === 'area' ? 'area' : 'line').slice(0, k), ...blank.slice(k)])
      const lw = latest.current.lower
      if (lw && lowerSeries) lowerSeries.setData([...buildData(R, lw.key, 'baseline').slice(0, k), ...blank.slice(k)])
      for (const g of Object.values(glow)) g.limit = k
    }
    let raf = 0, fallback = 0
    const finish = () => {
      setUpTo(getRows().length)
      for (const s of S) sMap[s.key].applyOptions({ autoscaleInfoProvider: (orig) => orig() })
      state.done = true
      applyMarkers()
      applyView()
    }
    if (still) finish()
    else {
      const N = getRows().length
      setUpTo(1); applyView()
      const t0 = performance.now() + 250, dur = 1700
      let lastK = 1
      const frame = (t) => {
        const pr = Math.max(0, Math.min(1, (t - t0) / dur)), e = 1 - Math.pow(1 - pr, 3)
        const k = Math.max(1, Math.round(e * N))
        if (k !== lastK) { setUpTo(k); lastK = k }
        if (pr < 1) raf = requestAnimationFrame(frame); else finish()
      }
      raf = requestAnimationFrame(frame)
      fallback = window.setTimeout(() => { if (!state.done) { cancelAnimationFrame(raf); finish() } }, 250 + dur + 700)
    }
    document.fonts?.ready.then(() => chart.applyOptions({ layout: { fontFamily: FONT } }))
    return () => { cancelAnimationFrame(raf); clearTimeout(fallback); chart.remove(); api.current = null }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [still, play, !!lower, seriesKey, timed])

  // New data from a poll: update in place (no draw-in, no new chart) and keep the owner's range, hidden lines and focus.
  useEffect(() => {
    const a = api.current
    if (!a || !a.done) return
    const R = latest.current.rows
    for (const s of series) a.sMap[s.key].setData(buildData(R, s.key, s.kind === 'area' ? 'area' : 'line'))
    if (lower && a.lowerSeries) a.lowerSeries.setData(buildData(R, lower.key, 'baseline'))
    applyMarkers()
    applyView()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sig])

  // Lower pane content (drop from peak <-> versus benchmark)
  useEffect(() => {
    const a = api.current
    if (!a || !a.lowerSeries || !lower) return
    a.lowerSeries.applyOptions(lowerStyles()[lower.style])
    if (a.done) a.lowerSeries.setData(buildData(latest.current.rows, lower.key, 'baseline'))
    a.lowerMark.applyOptions(a.markText(lower))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lower?.key, lower?.label, lower?.style])

  useEffect(() => { applyView() }, [range, hidden, focus, seriesKey, play]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { applyMarkers() }, [markers]) // eslint-disable-line react-hooks/exhaustive-deps

  const h = typeof height === 'number' ? { base: height } : height
  return <div className="prochart" ref={host} style={{ '--h-base': `${h.base}px`, '--h-md': `${h.md ?? h.base}px` }} role="img" aria-label={label} />
}

/**
 * ProChart: the professional performance chart (TradingView Lightweight Charts v5): crosshair, glowing lines with an end dot,
 * area for the headline series, dashed benchmark, a second pane underneath, animated draw-in, honest gaps for missing days.
 * The chart is created once; a poll that brings new numbers updates it in place and keeps range, hidden lines and focus.
 *
 * Props:
 *  rows    [{ date:'YYYY-MM-DD', <seriesKey>: number|null, ... }]  (null = no data: the line breaks, never bridges the day)
 *          or time-stamped [{ time: UTC seconds, at, date, ... }] (the intraday series from `useValueSeries`): the time axis and the
 *          crosshair label then read in the viewer's local time ('18:05', '26 Nov'); same glow, gradient and draw-in
 *  series  [{ key, label, color (resolved hex, use tok('--hold')), kind:'area'|'line', dashed?, lineStyle? 'dotted' (dashed lines that must differ by pattern) }] drawn in array order (last on top)
 *  lower   { key, label, style:'down'|'both' } | null    the lower pane (e.g. drop from peak)
 *  range   a value from `ranges` (default '1W' 7 days | '1M' 30 days | '3M' everything). Applied at creation as well as on change.
 *  ranges  [{ value, days|null }]  your own ranges, counted in calendar days back from the last row
 *  hidden  {key:bool}     focus key|null     baseline number (faint reference line, e.g. 100)     play (start the draw-in)
 *  format(n) -> string for axis and crosshair labels (default 2 decimals)     label  aria-label
 *  markers [{ time:'YYYY-MM-DD', kind:'buy'|'sell', text? }] drawn on the first area series (or first series); on a time-stamped
 *          chart a date marks that date's first point, and `time` (UTC seconds) or `at` the first point at or after it
 *  height  number | { base, md }  responsive without !important; md applies from 768px
 *  onHover(row|null) called as the crosshair moves (keep it a stable setState; do not re-render a whole page from it)
 */
export const ProChart = memo(function ProChart(props) {
  // one point draws no line: a lone dot on a day-one chart reads as broken, so it is an empty state like no rows at all
  if ((props.rows?.length ?? 0) < 2) return <EmptyState compact title="No history yet" />
  return <ProChartInner {...props} />
})
