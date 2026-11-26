import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

// voiceService.js uses webpack aliases, so evaluate just the self-contained owner rule from its source.
const source = readFileSync(new URL('../src/services/voiceService.js', import.meta.url), 'utf8')
const rule = source.slice(source.indexOf('const LOOPBACK_HOSTS'), source.indexOf('\n}\n', source.indexOf('export function resolveVoiceOwner')) + 2)
  .replace('export function', 'function')
const resolveVoiceOwner = new Function(`${rule}; return resolveVoiceOwner`)()

const loc = (hostname, search = '') => ({ hostname, search })

test('board kiosk (loopback) owns voice by default; remote pages are display only', () => {
  assert.equal(resolveVoiceOwner(loc('127.0.0.1')), true)
  assert.equal(resolveVoiceOwner(loc('localhost')), true)
  assert.equal(resolveVoiceOwner(loc('192.168.100.112')), false)
})

test('?voice=owner / ?voice=view override the host rule', () => {
  assert.equal(resolveVoiceOwner(loc('192.168.100.112', '?voice=owner')), true)
  assert.equal(resolveVoiceOwner(loc('127.0.0.1', '?voice=view')), false)
  assert.equal(resolveVoiceOwner(loc('192.168.100.112', '?voice=OWNER&x=1')), true)
})

test('without a browser location (Node, tests) the page is the owner', () => {
  assert.equal(resolveVoiceOwner(null), true)
})
