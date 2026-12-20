// Pure logic for describing the Crypto rule from the data (`rule` in GET /api/v2/crypto). Two modes exist:
//   top_coins   follow the largest coins, buy a coin on the day its trend turns up, up to N slots
//   fixed_list  follow a short fixed list, hold each coin whenever its own trend is up, cash otherwise
// A missing `rule` (an older server) behaves like top_coins, with the numbers taken from the settings.
import { finiteNumber } from '../utils/format.js'

const NAMES = { BTC: 'Bitcoin', ETH: 'Ether' }
export const symOf = (v) => String(v ?? '').split('/')[0].trim().toUpperCase() || '–'
/** "Bitcoin" for BTC or BTC/USDT, "Ether" for ETH, the symbol for anything else. */
export const coinName = (v) => NAMES[symOf(v)] ?? symOf(v)
/** "Bitcoin and Ether", "Bitcoin, Ether and SOL", "Bitcoin". */
export function coinList(coins) {
  const names = (Array.isArray(coins) ? coins : []).map(coinName)
  return names.length <= 1 ? (names[0] ?? '') : `${names.slice(0, -1).join(', ')} and ${names.at(-1)}`
}

/** What the page needs to say about the rule. `fallback` = { universeSize, maxSlots, slotPct } from the settings, used only when `rule` is missing. */
export function ruleModel(rule, fallback = {}) {
  const fixed = rule?.mode === 'fixed_list'
  const coins = Array.isArray(rule?.coins) ? rule.coins : []
  const maxSlots = finiteNumber(rule?.max_positions) ?? finiteNumber(fallback.maxSlots)
  const slotPct = finiteNumber(rule?.slot_pct) ?? finiteNumber(fallback.slotPct)
  const whenever = /whenever/i.test(rule?.entry ?? '') || fixed
  return {
    fixed, coins, maxSlots, slotPct, whenever,
    coinsText: coinList(coins),
    entryChip: fixed ? 'Held while the trend is up' : null,
    buyWords: whenever ? 'a coin whenever its trend is up' : 'a coin whose trend turns up',
    sellWords: 'when it turns down',
  }
}

/** The chips under the page title. */
export function ruleChips(model, universeLength, universeSize) {
  if (model.fixed) {
    return [
      model.coinsText || 'No coins',
      model.entryChip,
      model.slotPct == null ? null : `${model.slotPct % 1 ? model.slotPct : Math.round(model.slotPct)}% each`,
    ].filter(Boolean)
  }
  return [`Top ${universeLength || universeSize || 20} coins`, model.maxSlots == null ? 'Slots –' : `${model.maxSlots} slots`]
}

/** How many slots to draw: the rule's number, and never fewer than what is held. */
export const slotCount = (maxSlots, heldCount) => Math.max(finiteNumber(maxSlots) ?? 0, heldCount ?? 0)

/** "Trend up for 12 days" / "Trend down for 1 day" / "Trend not known yet". */
export function trendWords(state, days) {
  const d = finiteNumber(days)
  const word = state === 'bull' ? 'Trend up' : state === 'bear' ? 'Trend down' : null
  if (!word) return 'Trend not known yet'
  return d == null ? word : `${word} for ${d} ${d === 1 ? 'day' : 'days'}`
}

/** One sentence: what the bot will do next with this coin. */
export function nextStep({ held, state, whenever }) {
  if (state !== 'bull' && state !== 'bear') return held ? 'Held. There is no trend data, so the bot keeps it until the data returns.' : 'Waiting. There is no trend data yet.'
  if (held) return state === 'bull' ? 'Held. The bot sells when the trend turns down.' : 'Held, but the trend is down. The bot sells at the next run.'
  if (state === 'bull') return whenever ? 'The trend is up. The bot buys at the next run.' : 'Waiting. The bot buys when the trend turns up.'
  return 'Waiting. The bot buys when the trend turns up.'
}

/** The followed coins as cards, in the rule's order. A coin missing from `universe` still gets a card (no trend yet). */
export function coinCards(model, universe, positions) {
  const byPair = new Map((universe ?? []).map((u) => [symOf(u.pair), u]))
  const pos = new Map((positions ?? []).map((p) => [symOf(p.pair), p]))
  const order = model.coins.length ? model.coins.map(symOf) : (universe ?? []).map((u) => symOf(u.pair))
  return order.map((sym) => {
    const u = byPair.get(sym) ?? null
    const position = pos.get(sym) ?? null
    const held = Boolean(position) || Boolean(u?.held)
    const state = u?.state === 'bull' || u?.state === 'bear' ? u.state : null
    const days = finiteNumber(u?.days_since_flip)
    return { sym, pair: u?.pair ?? `${sym}/USDT`, name: coinName(sym), state, days, held, position, trend: trendWords(state, days), next: nextStep({ held, state, whenever: model.whenever }) }
  })
}

/** Slots for a fixed list: one per followed coin, each naming its coin. */
export const slotPlan = (cards) => cards.map((c) => ({ sym: c.sym, pair: c.pair, name: c.name, position: c.position }))
