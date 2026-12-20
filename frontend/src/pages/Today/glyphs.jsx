// One small picture per kind of timeline event. 16 px, stroked, drawn in currentColor.
const P = { fill: 'none', stroke: 'currentColor', strokeWidth: 1.6, strokeLinecap: 'round', strokeLinejoin: 'round' }
const svg = (children) => <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">{children}</svg>

export const GLYPH = {
  trade: svg(<><path d="M2.5 5.5h9M9 3l2.8 2.5L9 8" {...P} /><path d="M13.5 10.5h-9M7 8l-2.8 2.5L7 13" {...P} /></>),
  job: svg(<><circle cx="8" cy="8" r="5.6" {...P} /><path d="M8 4.8V8l2.2 1.4" {...P} /></>),
  problem: svg(<><path d="M8 2.2 14.2 13H1.8z" {...P} /><path d="M8 6.6v3M8 11.4v.1" {...P} /></>),
  fixed: svg(<><circle cx="8" cy="8" r="5.6" {...P} /><path d="m5.4 8.2 1.9 1.9 3.4-3.8" {...P} /></>),
  pause: svg(<><path d="M5.6 3.4v9.2M10.4 3.4v9.2" {...P} strokeWidth="2" /></>),
  resume: svg(<path d="M5 3.2v9.6L12.6 8z" {...P} />),
  request: svg(<><path d="M3.6 13.4V3M3.6 3.6h8.2l-1.6 2.6 1.6 2.6H3.6" {...P} /></>),
  decision: svg(<><path d="M3 4h10M3 8h6M3 12h10" {...P} /><path d="m10.6 7.8 1.4 1.4 2.4-2.6" {...P} /></>),
  start: svg(<path d="M8 1.8l1.7 4.2 4.5.4-3.4 3 1 4.4L8 11.4 4.2 13.8l1-4.4-3.4-3 4.5-.4z" {...P} />),
  stop: svg(<rect x="3.6" y="3.6" width="8.8" height="8.8" rx="2" {...P} />),
}
