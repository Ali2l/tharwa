// JS side of the tokens. Values live in tokens.css; this reads them so canvas and SVG code
// (charts, shader) never hard-codes a colour.
export const STRATEGY_KEYS = ['hold', 'hunt', 'crypto']

export const STRATEGY_LABEL = { hold: 'Hold', hunt: 'Hunting', crypto: 'Crypto' }
export const STRATEGY_BLURB = {
  hold: '25 large halal stocks',
  hunt: 'AI-written investment ideas',
  crypto: 'Daily swing trades',
}
// Route each strategy lives at.
export const STRATEGY_PATH = { hold: '/hold', hunt: '/hunt', crypto: '/crypto' }

const cache = new Map()
/** Resolve a CSS custom property to its value, e.g. tok('--hold') -> '#5b7cff'. Cached. */
export function tok(name) {
  if (typeof document === 'undefined') return ''
  if (!cache.has(name)) cache.set(name, getComputedStyle(document.documentElement).getPropertyValue(name).trim())
  return cache.get(name)
}

/** { color, ink, rgb } for a strategy key, resolved from the tokens. */
export function strategyTone(key) {
  return { color: tok(`--${key}`), ink: tok(`--${key}-ink`), rgb: tok(`--${key}-rgb`) }
}

export const STRATEGY_VARS = {
  hold: { '--s': 'var(--hold)', '--s-ink': 'var(--hold-ink)', '--s-rgb': 'var(--hold-rgb)' },
  hunt: { '--s': 'var(--hunt)', '--s-ink': 'var(--hunt-ink)', '--s-rgb': 'var(--hunt-rgb)' },
  crypto: { '--s': 'var(--crypto)', '--s-ink': 'var(--crypto-ink)', '--s-rgb': 'var(--crypto-rgb)' },
}

/** rgba() string from a #rrggbb colour */
export function alpha(hex, a) {
  const n = parseInt(hex.slice(1), 16)
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${a})`
}
