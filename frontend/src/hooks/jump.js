import { useEffect, useRef } from 'react'

/* "Jump to" from the command palette to something inside a page (a stock, a coin). The palette navigates, then calls emitJump(kind, id);
   the page that owns that kind listens with useJump(kind, handler). If the page is not mounted yet, the jump waits for it (4 s). */
const EVENT = 'mrm:jump'
let pending = null

export function emitJump(kind, id) {
  pending = { kind, id, at: Date.now() }
  window.dispatchEvent(new CustomEvent(EVENT, { detail: { kind, id } }))
}

/** Calls handler(id) for jumps of this kind, now or right after the page mounts. */
export function useJump(kind, handler) {
  const fn = useRef(handler)
  fn.current = handler
  useEffect(() => {
    const take = (id) => { pending = null; fn.current(id) }
    let t
    if (pending?.kind === kind && Date.now() - pending.at < 4000) { const id = pending.id; t = setTimeout(() => take(id), 150) }
    const on = (e) => { if (e.detail?.kind === kind) take(e.detail.id) }
    window.addEventListener(EVENT, on)
    return () => { clearTimeout(t); window.removeEventListener(EVENT, on) }
  }, [kind])
}

/** Runs cb(element) once the element exists (data may still be loading after a page change); gives up after about 3 s. */
export function whenElement(id, cb) {
  let tries = 0
  const look = () => {
    const el = document.getElementById(id)
    if (el) cb(el)
    else if (++tries < 20) setTimeout(look, 150)
  }
  look()
}
