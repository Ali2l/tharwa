import { useCallback, useMemo } from 'react'
import { useShellData, useUI, usePaletteCommands } from '../../state/ShellData.jsx'
import { useInViewOnce, useStill } from '../../hooks/ui.jsx'
import { PageHeader, Pill, Button, Icon } from '../../components'
import { localDay } from '../../utils/figures.js'
import { strategyRows } from './model.js'
import { Controls } from './Controls.jsx'
import { Health } from './Health.jsx'
import { Backup } from './Backup.jsx'
import { GeneralSettings, StrategySettings } from './Settings.jsx'
import './system.css'

export default function System() {
  const { overview, system, settings, v2system } = useShellData()
  const ui = useUI()
  const still = useStill()
  // pausing and resuming (confirm step, token prompt, results) is the shell's one flow; this page only shows its state
  const ctl = { request: ui.askControl, pending: ui.pending, results: ui.results, tokenOn: ui.tokenOn, forgetToken: ui.forgetToken, isCopy: ui.isCopy, hint: ui.blockHint }
  const [setRef, setSeen] = useInViewOnce()

  const o = overview.data
  const rows = useMemo(() => strategyRows(o, settings.data, ui.paused), [o, settings.data, ui.paused])
  const version = system.data?.info?.version ?? null
  const launched = o?.total?.started_at ?? null

  // depend on the stable refresh functions and ui.say only: `ui` itself changes whenever palette commands register
  const say = ui.say
  const rOverview = overview.refresh, rSystem = system.refresh, rSettings = settings.refresh, rBackup = v2system.refresh
  const refreshAll = useCallback(() => { rOverview(); rSystem(); rSettings(); rBackup(); say('Refreshing') }, [rOverview, rSystem, rSettings, rBackup, say])
  const jump = useCallback((id) => document.getElementById(id)?.scrollIntoView({ behavior: still ? 'auto' : 'smooth', block: 'start' }), [still])

  // Cmd+K: refresh and jumps (pause and resume, and forgetting the token, are in the shell's palette)
  const commands = useMemo(() => [
    { id: 'sys-refresh', label: 'Refresh system data', keywords: 'reload health settings', run: refreshAll },
    { id: 'sys-jump-health', label: 'Jump to health checks', keywords: 'disk memory internet database broker', run: () => jump('sys-health') },
    { id: 'sys-jump-settings', label: 'Jump to settings', keywords: 'config auto-pause split', run: () => jump('sys-settings') },
  ], [refreshAll, jump])
  usePaletteCommands('System', commands)

  return (
    <>
      <PageHeader title="System"
        meta={<>
          {version && <Pill tone="neutral">{version}</Pill>}
          {launched && <Pill tone="neutral">Launched {localDay(launched)}</Pill>}
        </>}
        actions={<Button size="sm" icon={Icon.refresh} onClick={refreshAll}>Refresh</Button>} />
      <div className="bento sys-page">
        <Controls overview={overview} rows={rows} botPaused={ui.paused} ctl={ctl} play />
        <Health system={system} overview={overview} settings={settings} botPaused={ui.paused} />
        <Backup v2system={v2system} />
        <div className="sys-settings-slot bento" ref={setRef}>
          <GeneralSettings settings={settings} play={setSeen} />
          <div className="sys-set-stack" style={{ '--c-lg': 6 }}>
            <StrategySettings strategy="hold" settings={settings} order={3} span={{ base: 12 }} />
            <StrategySettings strategy="crypto" settings={settings} order={5} span={{ base: 12 }} />
          </div>
          <StrategySettings strategy="hunt" settings={settings} order={4} span={{ base: 12, lg: 6 }} />
        </div>
      </div>
    </>
  )
}
