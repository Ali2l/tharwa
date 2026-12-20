import { useLayoutEffect, useMemo, useRef, useState, useEffect } from 'react'
import { hierarchy, treemap, treemapSquarify } from 'd3-hierarchy'
import { tok } from '../design/tokens.js'
import { useStill } from '../hooks/ui.jsx'
import './HeatMap.css'

/* The scale's three anchors come from tokens (--heat-neg, --heat-mid, --heat-pos), so the cells and the legend can never drift apart. */
let stopsCache = null
const triplet = (name) => tok(name).split(/\s+/).map(Number)
function stops() {
  if (!stopsCache) {
    const neg = triplet('--heat-neg'), mid = triplet('--heat-mid'), pos = triplet('--heat-pos')
    const mix = (a, b, k) => a.map((v, i) => Math.round(v + (b[i] - v) * k))
    stopsCache = [[-1, neg], [-0.5, mix(neg, mid, 0.55)], [-0.12, mix(neg, mid, 0.9)], [0, mid], [0.12, mix(mid, pos, 0.15)], [0.5, mix(mid, pos, 0.62)], [1, pos]]
  }
  return stopsCache
}
/** Diverging scale (t in -1..1): deep red -> graphite -> deep green. White text stays >= 4.5:1 at both ends, including the small value line. */
export function heatColor(t) {
  const S = stops()
  const x = Math.max(-1, Math.min(1, t))
  for (let i = 1; i < S.length; i++) {
    const [b, cb] = S[i], [a, ca] = S[i - 1]
    if (x <= b) { const k = (x - a) / (b - a); const c = ca.map((v, j) => Math.round(v + (cb[j] - v) * k)); return `rgb(${c[0]}, ${c[1]}, ${c[2]})` }
  }
  return `rgb(${S.at(-1)[1].join(', ')})`
}
/** HeatLegend: the colour scale as a small bar with its end values (pct units). Same tokens as the cells. */
export function HeatLegend({ domain = 12, format = (n) => `${n}%` }) {
  return (
    <span className="hm-scale mono" aria-hidden="true">
      <span>{format(-domain)}</span><i /><span>{format(domain)}</span>
    </span>
  )
}

/**
 * HeatMap: squarified treemap, grouped, coloured by change.
 * Props: items [{ id, label, group, weight, change (% units), sub? (small line under the change, e.g. a value) }]; groups (ordered names);
 * domain (% that saturates the colour); renderTip?(item) tooltip body (on a phone it opens as a sheet on tap); spotlightId (cell to pulse);
 * height (number | { base, md }, no !important needed); formatChange(n); play (start the intro);
 * onSelect(item): makes cells real buttons (Enter and Space). Without it cells are not tab stops.
 * Cell ids are `cell-<id>`: the command palette scrolls to `cell-<SYMBOL>` for "jump to stock", so a Hold page that shows its stocks should render a HeatMap or give rows the same ids.
 */
export function HeatMap({ items: rawItems, groups, domain = 12, renderTip, spotlightId, formatChange = (n) => `${n.toFixed(2)}%`, onSelect, height = 380, play = true }) {
  // a stock without a weight or a result cannot be sized or coloured honestly: leave it out (the page counts it itself)
  const items = useMemo(() => (rawItems ?? []).filter((i) => Number.isFinite(i?.weight) && i.weight > 0 && Number.isFinite(i?.change)), [rawItems])
  const hh = typeof height === 'number' ? { base: height } : height
  const ref = useRef(null)
  const still = useStill()
  const [size, setSize] = useState({ w: 0, h: 0 })
  const [hover, setHover] = useState(null)
  const [intro, setIntro] = useState(!still)
  useLayoutEffect(() => {
    const el = ref.current
    const ro = new ResizeObserver(([e]) => { const { width, height: h } = e.contentRect; setSize((s) => (Math.abs(s.w - width) < 1 && Math.abs(s.h - h) < 1 ? s : { w: Math.floor(width), h: Math.floor(h) })) })
    ro.observe(el)
    return () => ro.disconnect()
  }, [])
  useEffect(() => { if (!intro || !play) return; const t = setTimeout(() => setIntro(false), 2800); return () => clearTimeout(t) }, [intro, play])
  const layout = useMemo(() => {
    if (!size.w || !size.h) return null
    // a group the caller did not list is still drawn (after the listed ones), so no item can vanish from the map
    const listed = groups ?? []
    const names = [...listed, ...new Set(items.map((i) => i.group).filter((g) => !listed.includes(g)))].filter((g) => items.some((i) => i.group === g))
    if (!names.length) return null
    const root = hierarchy({ name: 'root', children: names.map((g) => ({ name: g, children: items.filter((i) => i.group === g).map((i) => ({ name: i.id, item: i })) })) })
      .sum((d) => d.item?.weight ?? 0).sort((a, b) => (b.value ?? 0) - (a.value ?? 0))
    treemap().tile(treemapSquarify.ratio(1.1)).size([size.w, size.h]).paddingInner((n) => (n.depth === 0 ? 5 : 2)).paddingTop((n) => (n.depth === 1 ? 18 : 0)).round(true)(root)
    return { groups: root.children ?? [], leaves: root.leaves().filter((l) => l.data.item) }
  }, [size.w, size.h, items, groups])
  const hovered = hover ? items.find((i) => i.id === hover.id) : null
  const sheet = size.w > 0 && size.w < 480 // phone: no hover, so a tap opens the details as a sheet along the bottom
  return (
    <div className={`hm ${intro ? 'is-intro' : ''}`} ref={ref} style={{ '--h-base': `${hh.base}px`, '--h-md': `${hh.md ?? hh.base}px` }} onMouseLeave={() => setHover(null)}
      onClick={(e) => { if (e.target === e.currentTarget) setHover(null) }}>
      {layout?.groups.map((g) => {
        const kids = g.leaves().map((l) => l.data.item).filter(Boolean)
        if (!kids.length) return null
        const wt = kids.reduce((a, k) => a + k.weight, 0)
        const mv = kids.reduce((a, k) => a + k.weight * k.change, 0) / wt
        const w = g.x1 - g.x0
        return (
          <div key={g.data.name} className="hm-group" style={{ left: g.x0, top: g.y0, width: w, height: g.y1 - g.y0 }}>
            <span className="hm-group-label"><b>{g.data.name}</b>{w > g.data.name.length * 7 + 60 && <span className="mono">{wt.toFixed(1)}%</span>}{w > g.data.name.length * 7 + 130 && <span className={`mono ${mv >= 0 ? 'up' : 'down'}`}>{formatChange(mv)}</span>}</span>
          </div>
        )
      })}
      {layout?.leaves.map((l) => {
        const it = l.data.item, w = l.x1 - l.x0, h = l.y1 - l.y0
        const fs = Math.max(11, Math.min(20, Math.min(w / 4, h / 2.6)))
        const delay = ((l.x0 + l.y0) / (size.w + size.h)) * 0.8 + 0.5
        const strength = Math.min(1, Math.abs(it.change) / domain)
        return (
          <div key={it.id} id={`cell-${it.id}`} tabIndex={onSelect ? 0 : -1} role={onSelect ? 'button' : 'img'}
            className={`hm-cell ${intro ? 'is-intro' : ''} ${spotlightId === it.id ? 'is-spot' : ''} ${hover?.id === it.id ? 'is-hover' : ''}`}
            style={{ left: l.x0, top: l.y0, width: w, height: h, background: heatColor(it.change / domain), animationDelay: intro ? `${delay}s` : undefined, '--glow': strength.toFixed(2), '--gc': it.change >= 0 ? '61 242 166' : '255 107 133',
              // a short cell that still shows its change line gets less padding, so the symbol is not cut at the top
              ...(h > 32 && h < 46 ? { paddingTop: 3, paddingBottom: 4 } : {}) }}
            aria-label={`${it.label}, weight ${it.weight.toFixed(2)}%, ${formatChange(it.change)}`}
            onClick={() => { onSelect?.(it); if (sheet) setHover((h) => (h?.id === it.id ? null : { id: it.id, x: 0, y: 0 })) }}
            onKeyDown={onSelect ? (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onSelect(it) } } : undefined}
            onMouseMove={(e) => { if (sheet) return; const b = ref.current.getBoundingClientRect(); setHover({ id: it.id, x: e.clientX - b.left, y: e.clientY - b.top }) }}
            onFocus={() => !sheet && setHover({ id: it.id, x: l.x0 + w / 2, y: l.y0 + h / 2 })} onBlur={() => !sheet && setHover(null)}>
            <span className="hm-sym" style={{ fontSize: fs }}>{it.label}</span>
            {h > 32 && w > 40 && <span className="hm-mv mono">{formatChange(it.change)}</span>}
            {h > 78 && w > 74 && it.sub && <span className="hm-val mono">{it.sub}</span>}
          </div>
        )
      })}
      {hovered && hover && renderTip && (
        <div className={`hm-tip ${sheet ? 'hm-tip--sheet' : ''}`} role="tooltip" style={sheet ? undefined : { left: Math.max(4, Math.min(hover.x + 14, size.w - 236)), top: hover.y + 14 + 190 > size.h ? Math.max(4, hover.y - 200) : hover.y + 14 }}>
          {renderTip(hovered)}
        </div>
      )}
    </div>
  )
}
