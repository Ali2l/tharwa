import { memo } from 'react'
import { Tile, TileHeader, Skeleton } from '../../components'
import { stamp } from '../../utils/figures.js'
import { noteAuthorLabel } from '../../data/console.js'

const Quote = () => (
  <svg className="today-quote" width="44" height="34" viewBox="0 0 44 34" aria-hidden="true">
    <defs><linearGradient id="today-q" x1="0" x2="1" y1="0" y2="1"><stop offset="0" stopColor="var(--hold-ink)" /><stop offset="1" stopColor="var(--hunt-ink)" /></linearGradient></defs>
    <path d="M0 34V19.6C0 8 5.4 1.6 16.6 0l1.6 5.6C12.2 7.2 9.6 10.6 9.4 15H18V34zM24.8 34V19.6C24.8 8 30.2 1.6 41.4 0L43 5.6c-6 1.6-8.6 5-8.8 9.4H43V34z" fill="url(#today-q)" opacity="0.9" />
  </svg>
)
const Spark = (
  <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 1.8l1.5 4.2 4.2 1.5-4.2 1.5L8 13.2 6.5 9 2.3 7.5 6.5 6z" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" /></svg>
)
const Pen = (
  <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="M2.6 13.4l.7-3L10.8 3a1.6 1.6 0 0 1 2.2 2.2l-7.5 7.5z" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" /><path d="M9.6 4.4l2 2" stroke="currentColor" strokeWidth="1.5" /></svg>
)

/** The operator's written review of the day, as a person's note rather than a data row. */
export const Review = memo(function Review({ note, loading, error, onRetry }) {
  return (
    <Tile eager order={1} spot="255 210 92" label="Daily review" span={{ base: 12, xl: 4 }} className="today-review">
      <TileHeader kicker={note?.text ? noteAuthorLabel(note.author) : 'Review of the day'} title="Daily review" />
      <div className="today-review-body">
        {loading ? <div className="today-review-skel"><Skeleton height={20} /><Skeleton height={20} width="92%" /><Skeleton height={20} width="78%" /><Skeleton height={20} width="60%" /></div>
          : error ? <p className="today-review-empty">The review could not load. <button type="button" className="today-link" onClick={onRetry}>Try again</button></p>
          : note?.text ? (
            <figure className="today-note">
              <Quote />
              <blockquote className="today-note-text">{note.text}</blockquote>
              <figcaption className="today-note-by"><span className={`today-note-pen ${note.author === 'auto' ? 'is-auto' : ''}`}>{note.author === 'auto' ? Spark : Pen}</span><span>{note.author === 'auto' ? 'Saved' : 'Written'} <span className="mono">{stamp(note.written_at)}</span></span></figcaption>
            </figure>
          ) : (
            <div className="today-review-none">
              <span className="today-note-pen is-big">{Pen}</span>
              <p className="today-review-empty">No review written for this day yet.</p>
            </div>
          )}
      </div>
    </Tile>
  )
})
