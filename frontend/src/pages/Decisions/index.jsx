import { useCallback, useMemo, useState } from 'react'
import { api } from '../../api.js'
import usePolling from '../../hooks/usePolling.js'
import { usePaletteCommands } from '../../state/ShellData.jsx'
import { PageHeader, Pill, Seg, Tile, Skeleton, EmptyState, Button } from '../../components'
import { DECISION_AREAS, filterDecisions, groupDecisionsByDay, mergeDecisions } from '../../data/console.js'
import { localDate } from '../../utils/figures.js'
import { useNow } from '../../hooks/ui.jsx'
import { Day } from './Day.jsx'
import './decisions.css'

const PAGE = 30

const Loading = () => (
  <div className="dec-day">
    <div className="dec-day-head"><Skeleton width={96} height={64} radius={14} /></div>
    <ul className="dec-list">{[0, 1, 2].map((i) => <li key={i}><Tile eager order={i} calm><Skeleton height={150} radius={16} /></Tile></li>)}</ul>
  </div>
)

/** Decisions: what the operator changed and why, newest first, grouped by day. */
export default function Decisions() {
  const first = usePolling('decisions', () => api.getDecisions(PAGE))
  const [older, setOlder] = useState([])
  const [more, setMore] = useState({ busy: false, error: null, end: false })
  const [area, setArea] = useState('all')
  const now = useNow()

  const all = useMemo(() => mergeDecisions(first.data, older), [first.data, older])
  const shown = useMemo(() => filterDecisions(all, area), [all, area])
  const days = useMemo(() => groupDecisionsByDay(shown), [shown])
  const today = localDate(now)
  const counts = useMemo(() => Object.fromEntries(DECISION_AREAS.map((a) => [a.value, a.value === 'all' ? all.length : all.filter((r) => r.area === a.value).length])), [all])
  const options = useMemo(() => DECISION_AREAS.map((a) => ({ value: a.value, label: <>{a.label} <b className="dec-seg-n">{counts[a.value]}</b></> })), [counts])
  // the first page says whether there may be more: a full page means maybe, a short one means that was everything
  const canMore = !more.end && (first.data?.length ?? 0) >= PAGE && all.length > 0

  const loadMore = useCallback(async () => {
    const before = Math.min(...all.map((r) => r.id))
    setMore((m) => ({ ...m, busy: true, error: null }))
    try {
      const rows = await api.getDecisions(PAGE, before)
      setOlder((o) => mergeDecisions(o, rows))
      setMore({ busy: false, error: null, end: rows.length < PAGE })
    } catch (e) {
      setMore((m) => ({ ...m, busy: false, error: e?.message || 'Could not load more.' }))
    }
  }, [all])

  const commands = useMemo(() => DECISION_AREAS.filter((a) => a.value !== 'all').map((a) => ({ id: `dec-${a.value}`, label: `Decisions: only ${a.label}`, keywords: 'filter area', run: () => setArea(a.value) })), [])
  usePaletteCommands('Decisions', commands)

  const failed = first.error && !first.data
  const loading = !first.data && !failed
  return (
    <>
      <PageHeader title="Decisions" meta={!loading && !failed && all.length ? <Pill tone="neutral">{all.length} recorded</Pill> : null}
        actions={!loading && !failed && all.length ? <div className="dec-filter"><Seg label="Filter by area" size="sm" value={area} onChange={setArea} options={options} /></div> : null} />
      <div className="dec-page">
        {failed ? <Tile eager><EmptyState tone="error" title="Decisions could not load" detail={first.error.message} action={{ label: 'Try again', onClick: first.refresh }} /></Tile>
          : loading ? <Loading />
          : !all.length ? <Tile eager calm><EmptyState title="No decisions recorded yet." /></Tile>
          : !shown.length ? <Tile eager calm><EmptyState title="No decisions in this area" action={{ label: 'Show all', onClick: () => setArea('all') }} /></Tile>
          : (
            <>
              {days.map((d) => <Day key={d.date} date={d.date} items={d.items} today={today} />)}
              {canMore && (
                <div className="dec-more">
                  <Button onClick={loadMore} aria-disabled={more.busy || undefined}>{more.busy ? 'Loading…' : 'Load more'}</Button>
                  {more.error && <span className="dec-more-err" role="alert">{more.error}</span>}
                </div>
              )}
              {more.end && all.length > PAGE && <p className="dec-end">That is everything.</p>}
            </>
          )}
      </div>
    </>
  )
}
