import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../../api.js'
import usePolling from '../../hooks/usePolling.js'
import { useHuntPolling, useShellData, useUI, usePaletteCommands } from '../../state/ShellData.jsx'
import { useStill } from '../../hooks/ui.jsx'
import { PageHeader, Pill, StatePill, Seg, Tile, Skeleton, EmptyState } from '../../components'
import { localDate, stamp } from '../../utils/figures.js'
import { finiteNumber } from '../../utils/format.js'
import { botPausedLabel } from '../../data/strategies.js'
import { closeDates, mergeWeeks, monthName, monthsOf, moveRows, strategyState, tallyOf, weekKey, weekLabel, weekShort } from './derive.js'
import { MovesBoard } from './MovesBoard.jsx'
import { Movers } from './Movers.jsx'
import { Ideas } from './Ideas.jsx'
import { Judge } from './Judge.jsx'
import { Costs } from './Costs.jsx'
import { Monthly } from './Monthly.jsx'
import { MonthHero } from './MonthHero.jsx'
import { WeeklyOff } from './WeeklyOff.jsx'
import './reports.css'

const STATE_LABEL = { off: 'Hunting off', paused: 'Hunting paused', active: 'Hunting active' }

/** Reports: the weekly report (biggest moves the bot caught or missed, ideas, the AI judge) and the monthly results per strategy. */
export default function Reports() {
  const { overview, settings } = useShellData()
  const ui = useUI()
  const still = useStill()
  const reports = usePolling('reports', api.getReports)
  const latest = useHuntPolling('missed-opportunities', api.getMissedOpportunities)
  // the daily closes: which close a month is counted from, and the month strip of the first screen when there is no weekly report
  const history = usePolling('history', api.getHistory)
  const closes = useMemo(() => closeDates(history.data?.points), [history.data])

  const weeks = useMemo(() => mergeWeeks(reports.data?.weekly, latest.data), [reports.data, latest.data])
  const months = useMemo(() => monthsOf(reports.data?.monthly), [reports.data])
  const [weekSel, setWeekSel] = useState(null)
  const [monthSel, setMonthSel] = useState(null)
  const [filter, setFilter] = useState('all')
  const [hot, setHot] = useState(null) // symbol highlighted across the tally and the table
  const week = weeks.find((w) => weekKey(w) === weekSel) ?? weeks[0] ?? null
  const month = months.find((m) => m.key === monthSel) ?? months.at(-1) ?? null
  const rows = useMemo(() => moveRows(week), [week])
  const tally = useMemo(() => tallyOf(rows), [rows])

  // Hunting writes the weekly report: off (settings, or the endpoint answers 503), paused, or active
  const huntState = latest.error?.status === 503 ? 'off' : strategyState('hunt', overview.data, settings.data)
  const states = useMemo(() => ({
    hold: strategyState('hold', overview.data, settings.data),
    hunt: huntState,
    crypto: strategyState('crypto', overview.data, settings.data),
  }), [overview.data, settings.data, huntState])

  // each strategy's return since launch (the Overview's figure), shown beside the month on the month-first screen
  const sinceLaunch = useMemo(() => Object.fromEntries((overview.data?.sleeves ?? []).map((x) => [x.name, finiteNumber(x.return_pct)])), [overview.data])
  const huntShown = huntState === 'active' && ui.paused ? 'paused' : huntState // the whole bot paused pauses Hunting too
  const pickWeek = useCallback((k) => { setWeekSel(k); setFilter('all'); setHot(null) }, [])
  const boardRef = useRef(null)
  const monthlyRef = useRef(null)
  const judgeRef = useRef(null)
  const jump = useCallback((ref) => () => ref.current?.scrollIntoView({ behavior: still ? 'auto' : 'smooth', block: 'start' }), [still])

  const weekKeys = weeks.map(weekKey).join(',')
  const monthKeys = months.map((m) => m.key).join(',')
  // no weekly report (Hunting writes it): the month's results carry the first screen and the weekly part is one plain state
  const monthFirst = !weeks.length
  const commands = useMemo(() => [
    ...(monthFirst ? [] : [
      { id: 'rp-all', label: 'Reports: show every big move', keywords: 'all moves weekly', run: () => { setFilter('all'); jump(boardRef)() } },
      { id: 'rp-missed', label: 'Reports: show the rises the bot did not own', keywords: 'missed opportunities weekly', run: () => { setFilter('missed'); jump(boardRef)() } },
      { id: 'rp-caught', label: 'Reports: show the stocks the bot owned', keywords: 'held caught weekly', run: () => { setFilter('caught'); jump(boardRef)() } },
      { id: 'rp-falls', label: 'Reports: show the falls the bot did not own', keywords: 'falls avoided weekly', run: () => { setFilter('falls'); jump(boardRef)() } },
      { id: 'rp-judge', label: 'Reports: jump to the analyst’s track record', keywords: 'judge spend hit rate', run: jump(judgeRef) },
    ]),
    { id: 'rp-monthly', label: 'Reports: jump to monthly results', keywords: 'monthly benchmark drop', run: jump(monthlyRef) },
    ...weeks.map((w) => ({ id: `rp-w-${weekKey(w)}`, label: `Reports: week of ${weekLabel(w)}`, keywords: 'weekly report week', run: () => { pickWeek(weekKey(w)); jump(boardRef)() } })),
    ...months.map((m) => ({ id: `rp-m-${m.key}`, label: `Reports: monthly results for ${m.long}`, keywords: 'month monthly', run: () => { setMonthSel(m.key); jump(monthlyRef)() } })),
  ], [weekKeys, monthKeys, monthFirst, jump, pickWeek]) // keyed by the week and month lists, so a 30 s poll with the same data keeps the same commands
  usePaletteCommands('Reports', commands)

  const loading = !reports.data && !reports.error
  const failed = reports.error && !reports.data
  const gen = week?.generated_at ? new Date(week.generated_at) : null
  const genOk = gen && Number.isFinite(gen.getTime())
  const weekOpts = useMemo(() => [...weeks].reverse().map((w) => ({ value: weekKey(w), label: weekShort(w), hint: `Week of ${weekLabel(w)}` })), [weeks])

  return (
    <>
      <PageHeader title="Reports"
        meta={<>
          {week && <Pill tone="neutral"><span className="mono">Week {weekLabel(week)}</span></Pill>}
          {genOk && <Pill tone="neutral"><span className="mono">Report {stamp(gen)}</span></Pill>}
          {huntShown && <StatePill state={huntShown} label={huntState === 'active' && ui.paused ? botPausedLabel : STATE_LABEL[huntShown]} />}
        </>}
        actions={weeks.length > 1 ? <WeekPicker options={weekOpts} value={weekKey(week)} onChange={pickWeek} /> : null} />

      {failed ? (
        <div className="bento"><Tile eager label="Reports"><EmptyState tone="error" title="Reports could not load" detail={reports.error.message} action={{ label: 'Try again', onClick: reports.refresh }} /></Tile></div>
      ) : loading ? (
        <div className="bento rp-page">
          <Tile eager className="rp-board" span={{ base: 12 }}><Skeleton height={620} radius={18} /></Tile>
          <Tile eager className="rp-tally" span={{ base: 12 }}><Skeleton height={300} radius={18} /></Tile>
          <Tile eager className="rp-ideas" span={{ base: 12 }}><Skeleton height={220} radius={18} /></Tile>
          <Tile eager className="rp-judge" span={{ base: 12 }}><Skeleton height={260} radius={18} /></Tile>
        </div>
      ) : monthFirst ? (
        <div className="bento rp-page rp-page--months">
          <div className="rp-slot rp-mhero-slot" ref={months.length > 1 ? undefined : monthlyRef}>
            <MonthHero month={month ?? monthName(localDate(overview.data?.as_of)?.slice(0, 7))} states={states} paused={ui.paused} closes={closes} launch={overview.data?.total?.started_at} sinceLaunch={sinceLaunch} />
          </div>
          <div className="rp-slot rp-off-slot"><WeeklyOff state={huntShown} /></div>
          {months.length > 1 && (
            <div className="rp-slot rp-monthly" ref={monthlyRef}>
              <Monthly months={months} month={month} onMonth={setMonthSel} states={states} paused={ui.paused} />
            </div>
          )}
        </div>
      ) : (
        <div className="bento rp-page">
          <div className="rp-slot rp-board" ref={boardRef}>
            <MovesBoard week={week} rows={rows} tally={tally} filter={filter} onFilter={setFilter} hot={hot} onHot={setHot} huntState={huntState} paused={ui.paused} />
          </div>
          <Movers report={week} className="rp-movers" onReason={setFilter} activeReason={filter} />
          <Ideas week={week} />
          <div className="rp-slot rp-judge" ref={judgeRef}><Judge week={week} weeks={weeks} cap={settings.data?.hunt?.daily_spend_cap_usd} /></div>
          <div className="rp-slot rp-monthly" ref={monthlyRef}>
            <Monthly months={months} month={month} onMonth={setMonthSel} states={states} paused={ui.paused} />
          </div>
          <Costs />
        </div>
      )}
    </>
  )
}

/** Week picker: the shared segmented control in a strip that scrolls sideways (up to 12 weeks), newest on the right. */
function WeekPicker({ options, value, onChange }) {
  const box = useRef(null)
  useEffect(() => {
    const el = box.current?.querySelector('[aria-checked="true"]')
    if (el && box.current) box.current.scrollLeft = el.offsetLeft - box.current.clientWidth / 2 + el.offsetWidth / 2
  }, [value])
  return (
    <div className="rp-weekpick">
      <span className="label rp-weekpick-label">Week</span>
      <div className="rp-weekpick-scroll" ref={box}><Seg label="Week" value={value} onChange={onChange} options={options} /></div>
    </div>
  )
}
