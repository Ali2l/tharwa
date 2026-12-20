import { BigNumber } from '../../components'

/** A headline figure: the odometer BigNumber, or a quiet en dash when the value is unknown (a heavy display dash would read as a bar). */
export function Fig({ text, size = 'lg', tone, glow, ...rest }) {
  if (text == null || text === '–') return <span className={`rp-nil rp-nil--${size}`}><span aria-hidden="true">–</span><span className="sr-only">unknown</span></span>
  return <BigNumber text={text} size={size} tone={tone} glow={glow} {...rest} />
}
