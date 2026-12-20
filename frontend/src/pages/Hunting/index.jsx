import { useCallback, useMemo } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { api } from '../../api.js'
import usePolling from '../../hooks/usePolling.js'
import { useHuntPolling, useShellData, useUI, usePaletteCommands, useValueSeries } from '../../state/ShellData.jsx'
import { useInViewOnce, useStill } from '../../hooks/ui.jsx'
import { PageHeader, Tile, Skeleton, EmptyState, StatePill, Pill, StrategyControl } from '../../components'
import { botPausedLabel, pausedLabel, shareLabel } from '../../data/strategies.js'
import { dayMove } from '../../data/series.js'
import { HuntHero } from './HuntHero.jsx'
import { JudgeTile } from './JudgeTile.jsx'
import { Lifelines } from './Lifelines.jsx'
import { Board } from './Board.jsx'
import { TrackRecord } from './TrackRecord.jsx'
import { Analyst } from './Analyst.jsx'
import { AnalystTest } from './AnalystTest.jsx'
import { Movers } from '../Reports/Movers.jsx'
import { IdeaDrawer } from './IdeaDrawer.jsx'
import { HuntOff } from './HuntOff.jsx'
import { GROUPS, boardOrder, groupTheses } from './derive.js'
import './hunting.css'


export default function Hunting() {
  const { id } = useParams()
  const nav = useNavigate()
  const still = useStill()
  const { overview, settings, intraday, hunting } = useShellData()
  const ui = useUI()
  const { theses } = useShellData() // shared with the palette (ideas), polled once
  const runs = useHuntPolling('hunt-judge-runs', api.getJudgeRuns)
  const missed = useHuntPolling('hunt-missed', api.getMissedOpportunities)
  const analystTest = useHuntPolling('analyst-test', api.getAnalystTest)
  // the off screen draws no value line, so Hunting's daily history is read only while Hunting is on
  const history = usePolling('hunt-history', () => api.getSleeveHistory('hunt'), { enabled: hunting === 'on' })
  const line = useValueSeries('hunt', history)
  const startedAt = overview.data?.total?.started_at
  const day = useMemo(() => dayMove({ key: 'hunt', daily: history.data?.points, intraday: intraday.data, launchAt: startedAt }), [history.data, intraday.data, startedAt])
  const [lifeRef, lifeSeen] = useInViewOnce('0px 0px -28% 0px') // draw once the chart is really in view, not when its header peeks in
  const [boardRef, boardSeen] = useInViewOnce()
  const [lowRef, lowSeen] = useInViewOnce()
  const [missRef, missSeen] = useInViewOnce()

  const o = overview.data
  const sleeve = o?.sleeves?.find((s) => s.name === 'hunt') ?? null
  const cfg = settings.data?.hunt
  const offInSettings = sleeve?.enabled === false || cfg?.enabled === false
  const off = offInSettings || theses.error?.status === 503
  const asOf = useMemo(() => (o?.as_of ? new Date(o.as_of) : null), [o?.as_of])
  const groups = useMemo(() => (theses.data ? groupTheses(theses.data) : null), [theses.data])
  const order = useMemo(() => (groups ? boardOrder(groups) : []), [groups])
  const counts = groups ? { waiting: groups.waiting.length, open: groups.open.length, closed: groups.closed.length } : null
  const paused = sleeve?.state === 'paused'

  const jump = useCallback((key) => {
    document.getElementById(key.startsWith('hunt-') ? key : `hunt-group-${key}`)?.scrollIntoView({ behavior: still ? 'auto' : 'smooth', block: 'start' })
  }, [still])
  const openIdea = useCallback((tid) => nav(`/hunt/${tid}`), [nav])
  const closeIdea = useCallback(() => nav('/hunt'), [nav])

  // palette: jumps inside this page (pausing and one entry per idea live in the shell's palette)
  const commands = useMemo(() => {
    if (off) return []
    return [
      ...GROUPS.map((g) => ({ id: `hj-${g.key}`, label: `Hunting: jump to ${g.label.toLowerCase()}`, keywords: 'board ideas', run: () => jump(g.key) })),
      { id: 'hj-time', label: 'Hunting: jump to the idea timeline', keywords: 'lifelines', run: () => jump('hunt-timeline') },
      { id: 'hj-track', label: 'Hunting: jump to the track record', keywords: 'score results conviction', run: () => jump('hunt-track') },
      { id: 'hj-runs', label: 'Hunting: jump to what the analyst saw', keywords: 'cost spend', run: () => jump('hunt-runs') },
      { id: 'hj-miss', label: 'Hunting: jump to top movers', keywords: 'missed opportunities week', run: () => jump('hunt-movers') },
    ]
  }, [off, jump])
  usePaletteCommands('Hunting', commands)

  if (overview.error && !o) return <Tile eager><EmptyState tone="error" title="Cannot reach the bot" detail={overview.error.message} action={{ label: 'Try again', onClick: overview.refresh }} /></Tile>
  if (!o || hunting == null) {
    return (
      <>
        <PageHeader title="Hunting" strategy="hunt" />
        <div className="bento"><Tile eager span={{ base: 12, xl: 8 }}><Skeleton height={360} radius={18} /></Tile><Tile eager span={{ base: 12, xl: 4 }}><Skeleton height={360} radius={18} /></Tile></div>
      </>
    )
  }
  if (!sleeve) return <><PageHeader title="Hunting" strategy="hunt" /><Tile eager strategy="hunt"><EmptyState title="Hunting is not set up" /></Tile></>

  if (off) {
    return (
      <>
        <PageHeader title="Hunting" strategy="hunt" meta={<StatePill state="off" />} />
        <HuntOff sleeve={sleeve} cfg={cfg} offInSettings={offInSettings} />
      </>
    )
  }

  const thesesLoading = !theses.data && !theses.error
  return (
    <>
      <PageHeader title="Hunting" strategy="hunt"
        meta={<>
          {paused ? <StatePill state="paused" label={pausedLabel(sleeve.state_reason)} /> : <StatePill state={sleeve.state} paused={ui.paused} label={ui.paused ? botPausedLabel : undefined} />}
          {shareLabel(sleeve.share_pct) && <Pill tone="hunt">{shareLabel(sleeve.share_pct)}</Pill>}
          <Pill tone="neutral">{sleeve.positions_count ?? '–'} positions</Pill>
        </>}
        actions={<StrategyControl strategy="hunt" />} />
      <div className="bento hunt-page">
        <HuntHero sleeve={sleeve} line={line} day={day} daily={history.data?.points} counts={counts} asOf={asOf} dim={ui.paused || paused} pausedLabel={paused ? pausedLabel(sleeve.state_reason) : ui.paused ? botPausedLabel : null} dropLimit={cfg?.drawdown_pause_pct} startedAt={o.total?.started_at} onJump={jump} />
        <JudgeTile runs={runs} cfg={cfg} asOf={asOf} play />
        <div ref={lifeRef}><Lifelines groups={groups} asOf={asOf} play={lifeSeen} selectedId={id} loading={thesesLoading} error={theses.error} onRetry={theses.refresh} /></div>
        <Analyst runs={runs} asOf={asOf} />
        <div ref={boardRef}><Board groups={groups} asOf={asOf} loading={thesesLoading} error={theses.error && !theses.data} onRetry={theses.refresh} selectedId={id} play={boardSeen} maxOpen={cfg?.max_open_theses} /></div>
        <AnalystTest poll={analystTest} />
        <div ref={lowRef}><TrackRecord list={theses.data} loading={thesesLoading} play={lowSeen} /></div>
        <div ref={missRef}><Movers id="hunt-movers" report={missed.data} loading={missed.loading} error={missed.error} onRetry={missed.refresh} linkTo="/reports" /></div>
      </div>
      <IdeaDrawer id={id} order={order} asOf={asOf} onClose={closeIdea} onGo={openIdea} />
    </>
  )
}
