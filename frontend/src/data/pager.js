// Pager maths and the remembered page size. Pure: the storage is passed in, so tests need no browser.
export const PAGE_SIZES = [5, 10, 50]
export const DEFAULT_SIZE = 10
/** A table with this many rows or fewer shows no pager. */
export const PAGER_MIN = 5

/** Anything that is not one of the offered sizes falls back to 10. */
export function normalizeSize(value) {
  const n = Number(value)
  return PAGE_SIZES.includes(n) ? n : DEFAULT_SIZE
}

const storageKey = (key) => `mrmrktkt.pager.${key}`

/** The remembered size for one table. Storage can be blocked or empty: the default is used then. */
export function readSize(key, storage = globalThis.localStorage) {
  try { return normalizeSize(storage?.getItem(storageKey(key))) } catch { return DEFAULT_SIZE }
}
export function writeSize(key, size, storage = globalThis.localStorage) {
  try { storage?.setItem(storageKey(key), String(normalizeSize(size))) } catch { /* not remembered */ }
}

/** Where a page starts and ends. `page` is 0-based and is clamped into range (a filter that shrinks the list never leaves an empty page).
    Up to PAGER_MIN rows there is no pager and every row shows. */
export function pageModel({ total, size = DEFAULT_SIZE, page = 0 }) {
  const count = Math.max(0, Math.floor(Number(total) || 0))
  const per = normalizeSize(size)
  if (count <= PAGER_MIN) return { visible: false, total: count, size: per, pages: 1, page: 0, start: 0, end: count, from: count ? 1 : 0, to: count, hasPrev: false, hasNext: false }
  const pages = Math.max(1, Math.ceil(count / per))
  const at = Math.min(Math.max(0, Math.floor(page) || 0), pages - 1)
  const start = at * per
  const end = Math.min(count, start + per)
  return { visible: true, total: count, size: per, pages, page: at, start, end, from: start + 1, to: end, hasPrev: at > 0, hasNext: at < pages - 1 }
}
