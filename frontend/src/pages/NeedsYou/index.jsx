import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { AnimatePresence, motion } from 'motion/react'
import { api } from '../../api.js'
import { useShellData, useUI, usePaletteCommands } from '../../state/ShellData.jsx'
import { useStill } from '../../hooks/ui.jsx'
import { PageHeader, Pill, Tile, Skeleton, EmptyState } from '../../components'
import { splitRequests } from '../../data/console.js'
import { Card } from './Card.jsx'
import { DoneList } from './DoneList.jsx'
import './needs.css'

const STAY_MS = 1500 // how long a finished card shows its tick before it moves to Done

function Empty() {
  return (
    <Tile eager order={1} calm label="Nothing needs you" span={{ base: 12 }} className="needs-empty">
      <svg width="88" height="88" viewBox="0 0 88 88" aria-hidden="true">
        <circle cx="44" cy="44" r="38" fill="none" stroke="var(--up)" strokeWidth="2" opacity="0.35" />
        <circle cx="44" cy="44" r="30" fill="rgb(var(--up-rgb) / 0.1)" stroke="var(--up)" strokeWidth="2.5" />
        <path d="M30 45.5 40 55 59 33" fill="none" stroke="var(--up)" strokeWidth="4.5" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
      <h2 className="display-tight needs-empty-title">Nothing needs you.</h2>
      <p className="needs-empty-line">The bot is looking after itself.</p>
    </Tile>
  )
}

/** Needs you: the short list of things only the owner can do. */
export default function NeedsYou() {
  const { requests } = useShellData()
  const ui = useUI()
  const still = useStill()
  const [stay, setStay] = useState({}) // id -> true while a finished card shows its tick
  const [busy, setBusy] = useState({})
  const timers = useRef({})
  useEffect(() => () => Object.values(timers.current).forEach(clearTimeout), [])

  // a card that was just marked done stays among the open ones until its tick has played
  const rows = useMemo(() => (requests.data ?? []).map((r) => (stay[r.id] && r.status !== 'open' ? { ...r, status: 'open', _done: true } : r)), [requests.data, stay])
  const { open, closed, urgent } = useMemo(() => splitRequests(rows), [rows])
  const refresh = requests.refresh

  const markDone = useCallback(async (row) => {
    if (busy[row.id] || ui.isCopy) return
    setBusy((b) => ({ ...b, [row.id]: true }))
    const res = await ui.write(() => api.markRequestDone(row.id), 'mark this done')
    setBusy((b) => { const n = { ...b }; delete n[row.id]; return n })
    if (!res.ok) return
    setStay((s) => ({ ...s, [row.id]: true }))
    await refresh()
    ui.say('Marked done')
    timers.current[row.id] = setTimeout(() => setStay((s) => { const n = { ...s }; delete n[row.id]; return n }), still ? 300 : STAY_MS)
  }, [busy, ui, refresh, still])

  const commands = useMemo(() => [{ id: 'needs-refresh', label: 'Needs you: refresh the list', keywords: 'reload requests', run: refresh }], [refresh])
  usePaletteCommands('Needs you', commands)

  const normals = open.length - urgent
  const span = (r) => (r.urgency === 'urgent' ? { '--c-base': 12 } : { '--c-base': 12, '--c-lg': normals === 1 ? 12 : 6, '--c-xl': normals <= 2 ? 6 : 4 })
  const failed = requests.error && !requests.data
  const loading = !requests.data && !failed
  return (
    <>
      <PageHeader title="Needs you"
        meta={!loading && !failed ? (open.length ? <><Pill tone="warn" dot live>{open.length} open</Pill>{urgent > 0 && <Pill tone="down">{urgent} urgent</Pill>}</> : <Pill tone="up" dot>All clear</Pill>) : null} />
      <div className="bento needs-page">
        {failed ? <Tile eager span={{ base: 12 }}><EmptyState tone="error" title="The list could not load" detail={requests.error.message} action={{ label: 'Try again', onClick: refresh }} /></Tile>
          : loading ? [0, 1, 2].map((i) => <Tile key={i} eager order={i} span={{ base: 12, xl: 4 }} className="needs-card"><Skeleton height={300} radius={18} /></Tile>)
          : (
            <>
              <AnimatePresence initial={false} mode="popLayout">
                {open.map((r, i) => (
                  <motion.div key={r.id} layout={!still} className="needs-slot" style={span(r)} exit={still ? undefined : { opacity: 0, scale: 0.96, transition: { duration: 0.35 } }}
                    transition={{ layout: { duration: 0.45, ease: [0.16, 1, 0.3, 1] } }}>
                    <Card row={r} order={i} done={Boolean(r._done)} busy={Boolean(busy[r.id])} isCopy={ui.isCopy} hint={ui.blockHint} onDone={markDone} />
                  </motion.div>
                ))}
              </AnimatePresence>
              {open.length === 0 && <Empty />}
              <DoneList rows={closed} loading={loading} />
            </>
          )}
      </div>
    </>
  )
}
