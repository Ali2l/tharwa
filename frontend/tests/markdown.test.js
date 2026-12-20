import test from 'node:test'
import assert from 'node:assert/strict'
import { firstSentence, inlineText, parseInline, parseMarkdown, prettyHeading, splitSections } from '../src/data/markdown.js'

test('headings, paragraphs, lists and rules', () => {
  const b = parseMarkdown('## market_view\n\nStocks are up.\nStill a bounce.\n\n- first\n- second\n  more words\n\n1. one\n2. two\n\n---\n')
  assert.deepEqual(b.map((x) => x.type), ['heading', 'p', 'list', 'list', 'hr'])
  assert.equal(inlineText(b[0].c), 'market_view'); assert.equal(inlineText(b[1].c), 'Stocks are up. Still a bounce.')
  assert.equal(b[2].ordered, false); assert.equal(b[2].items.length, 2); assert.equal(inlineText(b[2].items[1].c), 'second more words')
  assert.equal(b[3].ordered, true)
  assert.equal(prettyHeading('market_view'), 'Market view')
})

test('bold, italic and code, including nested bold', () => {
  const n = parseInline('a **bold and *em* text** and `x < y` and *it*')
  assert.deepEqual(n.map((x) => x.t), ['text', 'strong', 'text', 'code', 'text', 'em'])
  assert.deepEqual(n[1].c.map((x) => x.t), ['text', 'em', 'text'])
  assert.equal(inlineText(n), 'a bold and em text and x < y and it')
  assert.equal(inlineText(parseInline('snake_case_word and 2 * 3 * 4 and **open')), 'snake_case_word and 2 * 3 * 4 and **open')
})

test('a pipe table becomes a table', () => {
  const b = parseMarkdown('| Date | Event |\n|---|---|\n| Tue Dec 1 | **MRVL** earnings |\n| Wed Dec 2 | CRM earnings |\n\nAfter.')
  assert.equal(b[0].type, 'table'); assert.equal(b[0].head.length, 2); assert.equal(b[0].rows.length, 2)
  assert.equal(inlineText(b[0].rows[0][1]), 'MRVL earnings'); assert.equal(b[1].type, 'p')
})

test('HTML stays text; links keep their words and lose their address; images vanish', () => {
  const html = parseInline('<script>alert(1)</script> and <b>x</b>')
  assert.equal(html.length, 1); assert.equal(html[0].t, 'text'); assert.equal(html[0].v, '<script>alert(1)</script> and <b>x</b>')
  const link = parseInline('see [the report](javascript:alert(1)) now')
  assert.equal(inlineText(link), 'see the report now')
  assert.ok(!JSON.stringify(link).includes('javascript'))
  assert.equal(inlineText(parseInline('before ![pic](http://x/y.png) after')), 'before  after')
  assert.ok(!JSON.stringify(parseMarkdown('[a](http://evil) ![b](http://evil)')).includes('evil'))
  for (const b of parseMarkdown('<img src=x onerror=alert(1)>')) assert.equal(b.type, 'p')
})

test('sections: an intro, then each heading with its blocks', () => {
  const { intro, sections } = splitSections(parseMarkdown('**Brief**\n\n## market_view\n- a\n\n## What is moving\ntext'))
  assert.equal(intro.length, 1); assert.deepEqual(sections.map((s) => s.title), ['Market view', 'What is moving']); assert.equal(sections[0].blocks[0].type, 'list')
})

test('first sentence: markers stripped, cut at a sentence end or a word, never mid-word', () => {
  assert.equal(firstSentence('**Market brief for Friday, Nov 27.** My search budget ran out. More.'), 'Market brief for Friday, Nov 27.')
  assert.equal(firstSentence('## head\n\n- **Today:** Stocks bounce. Then fade.'), 'Today: Stocks bounce.')
  const long = firstSentence(`${'word '.repeat(80)}end.`, 60)
  assert.ok(long.endsWith('…')); assert.ok(!/\s…$/.test(long)); assert.ok(long.length <= 61); assert.ok(/word…$/.test(long))
  assert.equal(firstSentence(''), ''); assert.equal(firstSentence(null), '')
})

import { toPlain } from '../src/data/markdown.js'
test('plain card text: markers gone, scenarios on their own lines', () => {
  assert.equal(toPlain('Scenario 1: **CRM** closes up.Scenario 2: NOW flat.'), 'Scenario 1: CRM closes up.\nScenario 2: NOW flat.')
  assert.equal(toPlain('- a\n- b'), '• a\n• b'); assert.equal(toPlain(null), '')
})
