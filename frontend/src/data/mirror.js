import { DASH, stamp } from '../utils/figures.js'

export const COPY_CONTROL_HINT = 'Not available on a saved copy'

/** Only a saved copy needs a notice. Dates use the same local-time formatter as every page. */
export function mirrorStatusText(status, tz) {
  if (status?.source !== 'copy') return null
  const at = stamp(status.copy_at, { zone: true, tz })
  return at === DASH
    ? 'No saved copy yet. The bot cannot be reached from this computer.'
    : `Saved copy from ${at}. The bot cannot be reached from this computer.`
}

/** The notice split for display: the first sentence ("Saved copy from 26 Nov · 16:00 Riyadh.") is the lead, the rest is the reason. */
export function mirrorBannerParts(text) {
  if (!text) return null
  const i = text.indexOf('. ')
  return i < 0 ? { lead: text, rest: '' } : { lead: text.slice(0, i + 1), rest: text.slice(i + 2) }
}

export const REMOTE_CONTROL_HINT = 'View only on this address. Use Telegram to pause, resume or mark done.'
const LOCAL_HOSTS = new Set(['127.0.0.1', 'localhost', '::1', '[::1]'])
/** The bot only accepts writes from a page opened on a local address. */
export const isLocalHost = (hostname) => LOCAL_HOSTS.has(String(hostname ?? '').trim().toLowerCase())

/** The one rule for "can this page write?" (pause, resume, mark done, palette actions). Two reasons it can say no:
    a saved copy (the bot cannot be reached) and a remote address (the bot refuses writes from anywhere but this computer).
    Sample-data modes always write, as before. Returns { blocked, reason: 'copy' | 'remote' | null, hint }. */
export function writeAccess({ isCopy = false, hostname = '', fixtures = false } = {}) {
  if (fixtures) return { blocked: false, reason: null, hint: '' }
  if (isCopy) return { blocked: true, reason: 'copy', hint: COPY_CONTROL_HINT }
  if (!isLocalHost(hostname)) return { blocked: true, reason: 'remote', hint: REMOTE_CONTROL_HINT }
  return { blocked: false, reason: null, hint: '' }
}
