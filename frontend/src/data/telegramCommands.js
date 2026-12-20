// The bot's Telegram chat can do what a view-only device cannot. These are the exact command names it understands.

const STRATEGY_WORD = { hold: 'hold', hunt: 'hunting', hunting: 'hunting', crypto: 'crypto' }

/** "/pause" or "/resume" for the whole bot. */
export function botCommand(paused) {
  return paused ? '/resume' : '/pause'
}

/** "/pause_hold", "/pause_hunting", "/pause_crypto" (or "/resume_…" when it is paused). Null for an unknown strategy. */
export function strategyCommand(strategy, paused) {
  const word = STRATEGY_WORD[strategy]
  if (!word) return null
  return `${paused ? '/resume' : '/pause'}_${word}`
}

/** The pause or resume command for one target: 'all' or a strategy key. */
export function controlCommand(target, paused) {
  return target === 'all' ? botCommand(paused) : strategyCommand(target, paused)
}

/** "/done_7" for request 7. Null when the id is not a whole number above zero. */
export function doneCommand(id) {
  const n = typeof id === 'string' && /^\d+$/.test(id) ? Number(id) : id
  return Number.isInteger(n) && n > 0 ? `/done_${n}` : null
}

export const VIEW_ONLY_NOTE = "This device can look but not change anything. To pause the bot or mark a request done from here, use the bot's Telegram chat: /pause, /resume, /inbox."
