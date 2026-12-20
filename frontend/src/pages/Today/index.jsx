import { useCallback, useMemo } from 'react'
import { useSearchParams } from 'react-router-dom'
import { api } from '../../api.js'
import usePolling from '../../hooks/usePolling.js'
import { useShellData, useUI, usePaletteCommands } from '../../state/ShellData.jsx'
import { Tile, EmptyState } from '../../components'
import { shiftDate } from '../../data/console.js'
import { localDate } from '../../utils/figures.js'
import { Hero } from './Hero.jsx'
import { Review } from './Review.jsx'
import { StrategyTiles } from './StrategyTiles.jsx'
import { DailyChecks } from './DailyChecks.jsx'
import { DayTimeline } from './DayTimeline.jsx'
import { Upcoming } from './Upcoming.jsx'
import './today.css'

const DATE = /^\d{4}-\d{2}-\d{2}$/

/** Today: what happened on one day, in ten seconds. The day comes from the address (`#/today?date=2026-11-25`); no date means today. */
export default function Today() {
  const [params, setParams] = useSearchParams()
  const asked = DATE.test(params.get('date') ?? '') ? params.get('date') : null
  const { overview } = useShellData()
  const ui = useUI()
  const poll = usePolling(`today-${asked ?? 'now'}`, () => api.getToday(asked))
  const data = poll.data
  const date = data?.date ?? asked
  const launch = overview.data?.total?.started_at ? localDate(overview.data.total.started_at) : null
  const go = useCallback((d) => setParams(d ? { date: d } : {}), [setParams])
  const nav = useMemo(() => ({
    canPrev: Boolean(date) && (!launch || date > launch),
    canNext: Boolean(data) && !data.is_today,
    onPrev: () => go(shiftDate(date, -1)),
    onNext: () => go(shiftDate(date, 1)),
    onToday: () => go(null),
  }), [date, launch, data, go])

  const commands = useMemo(() => [
    { id: 'today-prev', label: 'Today: show the day before', keywords: 'yesterday previous', run: () => nav.canPrev && nav.onPrev() },
    { id: 'today-next', label: 'Today: show the next day', keywords: 'following', run: () => nav.canNext && nav.onNext() },
    { id: 'today-now', label: 'Today: back to today', keywords: 'now', run: nav.onToday },
  ], [nav])
  usePaletteCommands('Today', commands)

  const loading = !data && !poll.error
  if (poll.error && !data) {
    return (
      <div className="bento today-page">
        <h1 className="sr-only">Today</h1>
        <Tile eager span={{ base: 12 }}><EmptyState tone="error" title="The day could not load" detail={poll.error.message} action={{ label: 'Try again', onClick: poll.refresh }} /></Tile>
      </div>
    )
  }
  const isToday = data?.is_today ?? !asked
  return (
    <div className="bento today-page">
      <Hero date={date ?? ''} data={data} loading={loading} paused={ui.paused} nav={nav} />
      <Review note={data?.operator_note} loading={loading} />
      <StrategyTiles rows={data?.summary?.strategies} isToday={isToday} loading={loading} paused={ui.paused} />
      <DailyChecks checks={data?.checks} loading={loading} />
      <DayTimeline key={date ?? 'now'} items={data?.items} loading={loading} />
      <div className="today-side"><Upcoming items={data?.next} loading={loading} /></div>
    </div>
  )
}
