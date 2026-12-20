export const PLACEHOLDER = '–'

export function finiteNumber(value) {
  if (typeof value !== 'number' && typeof value !== 'string') return null
  if (typeof value === 'string' && !value.trim()) return null
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : null
}

export function number(value, decimals = 0) {
  const parsed = finiteNumber(value)
  if (parsed === null) return PLACEHOLDER
  return new Intl.NumberFormat('en-US', { minimumFractionDigits: decimals, maximumFractionDigits: decimals }).format(Object.is(parsed, -0) ? 0 : parsed)
}

export function money(value, { decimals = 2, signed = false } = {}) {
  const parsed = finiteNumber(value)
  if (parsed === null) return PLACEHOLDER
  return new Intl.NumberFormat('en-US', {
    style: 'currency', currency: 'USD', minimumFractionDigits: decimals,
    maximumFractionDigits: decimals, signDisplay: signed ? 'always' : 'auto',
  }).format(Object.is(parsed, -0) ? 0 : parsed)
}

// *_pct fields contain percentage points; fractions use fractionPercent.
function formatPercent(value, signed) {
  const parsed = finiteNumber(value)
  if (parsed === null) return PLACEHOLDER
  return new Intl.NumberFormat('en-US', {
    minimumFractionDigits: 1, maximumFractionDigits: 1, signDisplay: signed ? 'always' : 'auto',
  }).format(Object.is(parsed, -0) ? 0 : parsed) + '%'
}

export const levelPercent = (value) => formatPercent(value, false)
export const changePercent = (value) => formatPercent(value, true)

export function fractionPercent(value) {
  const parsed = finiteNumber(value)
  return parsed === null ? PLACEHOLDER : levelPercent(parsed * 100)
}

export function parseDate(value) {
  if (value === null || value === undefined || value === '') return null
  if (value instanceof Date) return Number.isFinite(value.getTime()) ? value : null
  if (typeof value !== 'string') return null
  const text = value.trim()
  // Calendar dates never shift to the previous date in western time zones.
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) {
    const [year, month, day] = text.split('-').map(Number)
    const result = new Date(year, month - 1, day, 12)
    return result.getFullYear() === year && result.getMonth() === month - 1 && result.getDate() === day ? result : null
  }
  if (!/^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/.test(text)) return null
  if (!parseDate(text.slice(0, 10))) return null
  // SQLAlchemy naive timestamps are UTC.
  const normalized = text.replace(' ', 'T') + (/[zZ]$|[+-]\d{2}:?\d{2}$/.test(text) ? '' : 'Z')
  const parsed = new Date(normalized)
  return Number.isFinite(parsed.getTime()) ? parsed : null
}

export function date(value, options = {}) {
  const parsed = parseDate(value)
  return parsed ? new Intl.DateTimeFormat('en-US', { year: 'numeric', month: 'short', day: 'numeric', ...options }).format(parsed) : PLACEHOLDER
}

export function dateTime(value) {
  if (typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value)) return date(value)
  const parsed = parseDate(value)
  return parsed ? new Intl.DateTimeFormat('en-US', {
    year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit',
  }).format(parsed) : PLACEHOLDER
}

export const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
