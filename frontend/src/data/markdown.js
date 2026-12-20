// A small, safe markdown reader for text written by a model that read the news. It returns plain data (blocks and inline nodes); the
// Markdown component turns that into React elements. Nothing here ever produces HTML, links or images: a link keeps its words and drops its
// address, an image is dropped, and an HTML tag stays literal text. Supported: headings, paragraphs, bold, italic, inline code, bullet and
// numbered lists, pipe tables, fenced code, rules. Anything else is plain text.

/* ---------------------------------------------------------------- inline */

/** Inline nodes: { t: 'text', v } | { t: 'strong', c } | { t: 'em', c } | { t: 'code', v }. */
export function parseInline(src) {
  const s = String(src ?? '')
  const out = []
  let text = ''
  const flush = () => { if (text) { out.push({ t: 'text', v: text }); text = '' } }
  let i = 0
  while (i < s.length) {
    const ch = s[i]
    // an image: dropped (its alt text and address both)
    if (ch === '!' && s[i + 1] === '[') {
      const m = /^!\[[^\]]*\]\((?:[^()]|\([^()]*\))*\)/.exec(s.slice(i))
      if (m) { i += m[0].length; continue }
    }
    // a link: its words stay, its address goes
    if (ch === '[') {
      const m = /^\[([^\]]*)\]\((?:[^()]|\([^()]*\))*\)/.exec(s.slice(i))
      if (m) { flush(); out.push(...parseInline(m[1])); i += m[0].length; continue }
    }
    if (ch === '`') {
      const end = s.indexOf('`', i + 1)
      if (end > i + 1) { flush(); out.push({ t: 'code', v: s.slice(i + 1, end) }); i = end + 1; continue }
    }
    if (ch === '*' && s[i + 1] === '*') {
      const end = s.indexOf('**', i + 2)
      if (end > i + 2) { flush(); out.push({ t: 'strong', c: parseInline(s.slice(i + 2, end)) }); i = end + 2; continue }
    }
    if (ch === '_' && s[i + 1] === '_' && (i === 0 || /\W/.test(s[i - 1]))) {
      const end = s.indexOf('__', i + 2)
      if (end > i + 2) { flush(); out.push({ t: 'strong', c: parseInline(s.slice(i + 2, end)) }); i = end + 2; continue }
    }
    if (ch === '*' && s[i + 1] !== '*' && s[i + 1] !== ' ' && s[i + 1] !== undefined) {
      let end = i + 1
      while ((end = s.indexOf('*', end)) !== -1 && (s[end + 1] === '*' || s[end - 1] === ' ')) end += 1 // skip a bold marker or a spaced star
      if (end > i + 1) { flush(); out.push({ t: 'em', c: parseInline(s.slice(i + 1, end)) }); i = end + 1; continue }
    }
    text += ch
    i += 1
  }
  flush()
  return out
}

/** The words of inline nodes, with every marker gone. */
export const inlineText = (nodes) => (nodes ?? []).map((n) => (n.t === 'text' || n.t === 'code' ? n.v : inlineText(n.c))).join('')

/* ---------------------------------------------------------------- blocks */

const cells = (line) => {
  const parts = line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|')
  return parts.map((c) => c.trim())
}
const isSep = (line) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(line) && line.includes('-') && line.includes('|')

/** Blocks: heading { level, c } | p { c } | list { ordered, items: [{ c, depth }] } | table { head, rows } | code { v } | hr. */
export function parseMarkdown(src) {
  const lines = String(src ?? '').replace(/\r\n?/g, '\n').split('\n')
  const blocks = []
  let para = []
  const flushPara = () => { if (para.length) { blocks.push({ type: 'p', c: parseInline(para.join(' ')) }); para = [] } }
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]
    if (!line.trim()) { flushPara(); continue }
    if (/^\s*```/.test(line)) {
      flushPara()
      const body = []
      i += 1
      while (i < lines.length && !/^\s*```/.test(lines[i])) body.push(lines[i++])
      blocks.push({ type: 'code', v: body.join('\n') })
      continue
    }
    const h = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/.exec(line)
    if (h) { flushPara(); blocks.push({ type: 'heading', level: h[1].length, c: parseInline(h[2]) }); continue }
    if (/^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(line)) { flushPara(); blocks.push({ type: 'hr' }); continue }
    if (line.trim().startsWith('|') && i + 1 < lines.length && isSep(lines[i + 1])) {
      flushPara()
      const head = cells(line).map(parseInline)
      const rows = []
      i += 2
      while (i < lines.length && lines[i].trim().startsWith('|')) rows.push(cells(lines[i++]).map(parseInline))
      i -= 1
      blocks.push({ type: 'table', head, rows })
      continue
    }
    const li = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/.exec(line)
    if (li) {
      flushPara()
      const ordered = /\d/.test(li[2])
      const last = blocks.at(-1)
      const depth = Math.min(2, Math.floor(li[1].length / 2))
      const item = { c: parseInline(li[3]), depth }
      if (last?.type === 'list' && last.ordered === ordered) last.items.push(item)
      else blocks.push({ type: 'list', ordered, items: [item] })
      continue
    }
    const last = blocks.at(-1)
    if (!para.length && last?.type === 'list' && /^\s+\S/.test(line)) { // a wrapped line of the last list item
      const item = last.items.at(-1)
      item.c = [...item.c, { t: 'text', v: ` ${line.trim()}` }]
      continue
    }
    para.push(line.trim())
  }
  flushPara()
  return blocks
}

/* ---------------------------------------------------------------- helpers for the pages */

/** "market_view" -> "Market view". */
export function prettyHeading(text) {
  const t = String(text ?? '').replace(/[_]+/g, ' ').trim()
  return t ? t.charAt(0).toUpperCase() + t.slice(1) : ''
}

/** Intro (blocks before the first heading) and sections (each heading with its blocks, title tidied). */
export function splitSections(blocks) {
  const intro = []
  const sections = []
  for (const b of blocks) {
    if (b.type === 'heading') sections.push({ title: prettyHeading(inlineText(b.c)), level: b.level, blocks: [] })
    else (sections.at(-1)?.blocks ?? intro).push(b)
  }
  return { intro, sections }
}

const blockText = (b) => (b.type === 'p' ? inlineText(b.c) : b.type === 'list' ? b.items.map((i) => inlineText(i.c)).join(' ') : b.type === 'heading' ? inlineText(b.c) : '')

/** The first plain sentence of a text: markers gone, cut at a sentence end (never mid-word; "…" only when no sentence end is near). */
export function firstSentence(src, max = 220) {
  const first = parseMarkdown(src).find((b) => b.type === 'p' || b.type === 'list')
  const text = first ? blockText(first).replace(/\s+/g, ' ').trim() : ''
  if (!text) return ''
  const m = /^(.+?[.!?])(?=\s|$)/.exec(text)
  const sentence = m ? m[1] : text
  if (sentence.length <= max) return sentence
  const cut = sentence.slice(0, max)
  const space = cut.lastIndexOf(' ')
  return `${(space > 40 ? cut.slice(0, space) : cut).replace(/[\s,;:(\-–]+$/, '')}…`
}

/** Model text as plain lines: markers gone, one line per paragraph or list item, and "Scenario 2:" starting its own line. For small card text. */
export function toPlain(src) {
  const text = String(src ?? '').replace(/\s*(Scenario \d+:)/g, '\n\n$1')
  return parseMarkdown(text).map((b) => (b.type === 'list' ? b.items.map((i) => `• ${inlineText(i.c)}`).join('\n') : blockText(b))).filter(Boolean).join('\n')
}
