import { useEffect, useRef } from 'react'
import { Command } from 'cmdk'
import { useNavigate } from 'react-router-dom'
import { useUI, useShellData } from '../state/ShellData.jsx'
import { emitJump } from '../hooks/jump.js'
import { strategyRows } from '../data/strategies.js'
import { picksFor } from '../data/derive.js'
import { NAV } from './nav.js'
import { Kbd } from './Pill.jsx'
import { Icon } from './Button.jsx'
import { num, pct } from '../utils/figures.js'
import './CommandPalette.css'

// Every word the owner types must start a word of the item (any order), so "pause hunting" finds "Pause Hunting".
// Punctuation is ignored on both sides. Items whose words start with the whole query in order rank first.
const words = (t) => t.toLowerCase().replace(/[^\p{L}\p{N}.%$ ]+/gu, ' ').split(/\s+/).filter(Boolean)
function filter(value, search) {
  const q = words(search)
  if (!q.length) return 1
  const w = words(value)
  if (!q.every((t) => w.some((x) => x.startsWith(t)))) return value.toLowerCase().includes(search.toLowerCase().trim()) ? 0.5 : 0
  const phrase = w.join(' ').includes(q.join(' '))
  const first = w[0]?.startsWith(q[0])
  return phrase ? (first ? 1 : 0.9) : first ? 0.8 : 0.7
}

/**
 * CommandPalette: Cmd/Ctrl+K (or /). Built-in: go to a page, pause or resume the bot or one strategy (asks first), jump to a Hold stock,
 * a Hunting idea or a Crypto coin (the pages select it through useJump).
 * Pages add their own groups with usePaletteCommands(group, items) from state/ShellData.jsx; an item may carry an `icon` (node), otherwise a default glyph keeps every row aligned.
 */
export function CommandPalette() {
  const ui = useUI()
  const { hold, crypto, theses, overview, settings } = useShellData()
  const nav = useNavigate()
  const { paletteOpen, setPaletteOpen } = ui
  // give focus back to whatever opened the palette when it closes
  const opener = useRef(null)
  useEffect(() => {
    if (paletteOpen) { opener.current = document.activeElement; return }
    const el = opener.current
    opener.current = null
    if (el && el !== document.body) requestAnimationFrame(() => setTimeout(() => el.focus?.(), 0))
  }, [paletteOpen])
  useEffect(() => {
    const onKey = (e) => {
      const typing = e.target instanceof HTMLElement && e.target.closest('input, textarea, [contenteditable]') != null
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); setPaletteOpen((o) => !o); return }
      // single-key shortcuts never fire while a control owns the keys (inputs, buttons, radio groups, data-local-keys)
      const ownsKeys = e.target instanceof HTMLElement && e.target.closest('button, [role=radio], [role=tab], [data-local-keys]') != null
      if (typing || ownsKeys || e.metaKey || e.ctrlKey || e.altKey || ui.confirmOpen || paletteOpen) return
      if (document.querySelector('[aria-modal="true"]')) return // an open idea (or any dialog) keeps its own keys
      if (e.key === '/') { e.preventDefault(); setPaletteOpen(true); return }
      const n = Number(e.key)
      if (n >= 1 && n <= NAV.length) nav(NAV[n - 1].to)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [setPaletteOpen, ui.confirmOpen, paletteOpen, nav])
  const run = (fn) => () => { setPaletteOpen(false); setTimeout(fn, 60) }
  const stocks = hold.data?.positions ?? []
  const coins = [...(crypto.data?.universe ?? [])].filter((u) => u?.pair).sort((a, b) => (a.volume_rank ?? 99) - (b.volume_rank ?? 99))
  const ideas = Array.isArray(theses.data) ? theses.data : []
  const strategies = strategyRows(overview.data, settings.data, ui.paused).filter((r) => r.present && r.mode !== 'off')
  const coinSym = (pair) => String(pair).split('/')[0]
  return (
    <Command.Dialog open={paletteOpen} onOpenChange={setPaletteOpen} label="Command menu" className="palette" overlayClassName="palette-overlay" contentClassName="palette-content" loop filter={filter}>
      <div className="palette-input">
        <span className="palette-icon" aria-hidden="true">{Icon.search}</span>
        <Command.Input placeholder="Search pages, stocks, commands" />
        <Kbd>esc</Kbd>
      </div>
      <Command.List className="palette-list">
        <Command.Empty className="palette-empty">Nothing matches.</Command.Empty>
        <Command.Group heading="Go to">
          {NAV.map((n, i) => (
            <Command.Item key={n.to} value={`Go to ${n.label}`} onSelect={run(() => nav(n.to))}>
              <span className="pi-icon">{Icon[n.icon]}</span><span className="pi-label">{n.label}</span><Kbd>{i + 1}</Kbd>
            </Command.Item>
          ))}
        </Command.Group>
        <Command.Group heading="Pause">
          {ui.paused
            ? <Command.Item value="Resume bot start" disabled={ui.isCopy} title={ui.isCopy ? ui.blockHint : undefined} onSelect={run(() => ui.setPaused(false))}><span className="pi-icon">{Icon.play}</span><span className="pi-label">Resume bot</span></Command.Item>
            : <Command.Item value="Pause bot stop" disabled={ui.isCopy} title={ui.isCopy ? ui.blockHint : undefined} onSelect={run(() => ui.askControl('pause', 'all'))}><span className="pi-icon">{Icon.pause}</span><span className="pi-label">Pause bot</span><span className="pi-note">asks first</span></Command.Item>}
          {strategies.map((r) => {
            const resume = r.mode === 'paused'
            return (
              <Command.Item key={r.key} value={`${resume ? 'Resume' : 'Pause'} ${r.label} ${resume ? 'start' : 'stop halt'} strategy`} disabled={ui.isCopy} title={ui.isCopy ? ui.blockHint : undefined} onSelect={run(() => ui.askControl(resume ? 'resume' : 'pause', r.key))}>
                <span className="pi-icon">{resume ? Icon.play : Icon.pause}</span><span className="pi-label">{resume ? 'Resume' : 'Pause'} {r.label}</span><span className="pi-note">asks first</span>
              </Command.Item>
            )
          })}
          {ui.tokenOn && <Command.Item value="forget control token clear" onSelect={run(ui.forgetToken)}><span className="pi-icon">{Icon.key}</span><span className="pi-label">Forget control token</span></Command.Item>}
        </Command.Group>
        {Object.entries(ui.registry).map(([id, g]) => (
          <Command.Group key={id} heading={g.heading}>
            {g.items.map((it) => (
              <Command.Item key={it.id} value={`${it.label} ${it.keywords ?? ''}`} onSelect={run(it.run)}>
                <span className="pi-icon" aria-hidden="true">{it.icon ?? '›'}</span><span className="pi-label">{it.label}</span>{it.hint && <span className="pi-note">{it.hint}</span>}
              </Command.Item>
            ))}
          </Command.Group>
        ))}
        {stocks.length > 0 && (
          <Command.Group heading="Hold stocks">
            {stocks.map((h) => (
              <Command.Item key={h.symbol} value={`stock ${h.symbol}`} onSelect={run(() => { nav('/hold'); emitJump('stock', h.symbol) })}>
                <span className="pi-sym">{h.symbol}</span><span className="pi-label dim">weight {num(h.weight_pct, 2)}% · rank {h.rank ?? '–'}</span>
                <span className={`pi-fig mono ${h.pnl_pct >= 0 ? 'up' : 'down'}`}>{pct(h.pnl_pct, 1)}</span>
              </Command.Item>
            ))}
          </Command.Group>
        )}
        {ideas.length > 0 && (
          <Command.Group heading="Hunting ideas">
            {ideas.map((t) => (
              <Command.Item key={t.id} value={`idea ${t.proposal?.title ?? ''} ${picksFor(t).join(' ')}`} onSelect={run(() => nav(`/hunt/${encodeURIComponent(t.id)}`))}>
                <span className="pi-icon" aria-hidden="true">{Icon.hunt}</span><span className="pi-label">{t.proposal?.title ?? 'Untitled idea'}</span><span className="pi-note">{String(t.status ?? '').replace(/_/g, ' ')}</span>
              </Command.Item>
            ))}
          </Command.Group>
        )}
        {coins.length > 0 && (
          <Command.Group heading="Crypto coins">
            {coins.map((u) => (
              <Command.Item key={u.pair} value={`coin ${u.pair} crypto`} onSelect={run(() => { nav('/crypto'); emitJump('coin', u.pair) })}>
                <span className="pi-sym">{coinSym(u.pair)}</span><span className="pi-label dim">{u.volume_rank == null ? (u.state === 'bull' ? 'trend up' : u.state === 'bear' ? 'trend down' : 'crypto') : `rank ${u.volume_rank}`}{u.held ? ' · held' : ''}</span>
                <span className="pi-note">{u.state === 'bull' ? 'trend up' : u.state === 'bear' ? 'trend down' : 'no data'}</span>
              </Command.Item>
            ))}
          </Command.Group>
        )}
      </Command.List>
      <div className="palette-foot" aria-hidden="true">
        <span><Kbd>{'↑'}</Kbd><Kbd>{'↓'}</Kbd> move</span><span><Kbd>{'↵'}</Kbd> run</span><span><Kbd>esc</Kbd> close</span>
      </div>
    </Command.Dialog>
  )
}
