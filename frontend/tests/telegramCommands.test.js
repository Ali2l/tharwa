import test from 'node:test'
import assert from 'node:assert/strict'
import { botCommand, strategyCommand, controlCommand, doneCommand, VIEW_ONLY_NOTE } from '../src/data/telegramCommands.js'

test('whole bot: pause when running, resume when paused', () => {
  assert.equal(botCommand(false), '/pause')
  assert.equal(botCommand(true), '/resume')
})

test('each strategy has its own command, hunt is spelled hunting', () => {
  assert.equal(strategyCommand('hold', false), '/pause_hold')
  assert.equal(strategyCommand('hunt', false), '/pause_hunting')
  assert.equal(strategyCommand('crypto', false), '/pause_crypto')
  assert.equal(strategyCommand('hold', true), '/resume_hold')
  assert.equal(strategyCommand('hunt', true), '/resume_hunting')
  assert.equal(strategyCommand('crypto', true), '/resume_crypto')
  assert.equal(strategyCommand('bonds', false), null)
})

test('a control target is the bot or a strategy', () => {
  assert.equal(controlCommand('all', true), '/resume')
  assert.equal(controlCommand('crypto', false), '/pause_crypto')
})

test('done command uses the request id and refuses anything else', () => {
  assert.equal(doneCommand(7), '/done_7')
  assert.equal(doneCommand('12'), '/done_12')
  for (const bad of [0, -3, 1.5, 'abc', '1; x', null, undefined]) assert.equal(doneCommand(bad), null)
  assert.match(VIEW_ONLY_NOTE, /\/pause, \/resume, \/inbox/)
})
