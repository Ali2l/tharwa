import { useShellData, useUI } from '../state/ShellData.jsx'
import { strategyRow } from '../data/strategies.js'
import { STRATEGY_LABEL } from '../design/tokens.js'
import { Button, Icon } from './Button.jsx'
import { CommandHint } from './CommandHint.jsx'
import { strategyCommand } from '../data/telegramCommands.js'

/**
 * StrategyControl: the one Pause / Resume button for a single strategy (page header actions). It asks first through the shell's
 * confirm step, so Hold, Hunting, Crypto and System all word it the same way, and a 401 opens the shell's token prompt.
 * Shows nothing while the strategy is switched off or unknown. Props: strategy 'hold' | 'hunt' | 'crypto', size.
 */
export function StrategyControl({ strategy, size }) {
  const { overview, settings } = useShellData()
  const ui = useUI()
  const row = strategyRow(strategy, overview.data, settings.data, ui.paused)
  if (!row || !row.present || row.mode === 'off') return null
  const resume = row.mode === 'paused'
  const name = STRATEGY_LABEL[strategy]
  const busy = ui.pending[strategy] != null
  return (
    <CommandHint command={strategyCommand(strategy, resume)}>
    <Button size={size} variant={resume ? 'up' : 'ghost'} icon={resume ? Icon.play : Icon.pause} aria-disabled={ui.isCopy || busy || undefined} aria-label={`${resume ? 'Resume' : 'Pause'} ${name}`}
      onClick={() => ui.askControl(resume ? 'resume' : 'pause', strategy)}>
      {resume ? 'Resume' : 'Pause'} {name}
    </Button>
    </CommandHint>
  )
}
