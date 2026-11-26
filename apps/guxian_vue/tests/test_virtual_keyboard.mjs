import assert from 'node:assert/strict'
import fs from 'node:fs/promises'

const source = await fs.readFile(
  new URL('../src/utils/virtualKeyboard.js', import.meta.url),
  'utf8'
)
const moduleUrl = `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`
const keyboard = await import(moduleUrl)
let passed = 0

function test(name, fn) {
  fn()
  passed += 1
  console.log(`  ✓ ${name}`)
}

test('offers Chinese, English, and numeric layouts', () => {
  assert.deepEqual(Object.keys(keyboard.KEYBOARD_LAYOUTS), ['en', 'zh', 'num'])
  assert.equal(keyboard.KEYBOARD_LAYOUTS.zh.flat().includes('水'), true)
})

test('inserts at and replaces the active selection', () => {
  assert.deepEqual(keyboard.editText('abcd', 2, 2, 'X'), { value: 'abXcd', cursor: 3 })
  assert.deepEqual(keyboard.editText('abcd', 1, 3, '水'), { value: 'a水d', cursor: 2 })
})

test('backspace handles selections and the start boundary', () => {
  assert.deepEqual(keyboard.editText('abcd', 2, 2, 'backspace'), { value: 'acd', cursor: 1 })
  assert.deepEqual(keyboard.editText('abcd', 1, 3, 'backspace'), { value: 'ad', cursor: 1 })
  assert.deepEqual(keyboard.editText('abcd', 0, 0, 'backspace'), { value: 'abcd', cursor: 0 })
})

test('supports spaces and uppercase English', () => {
  assert.deepEqual(keyboard.editText('a', 1, 1, 'space'), { value: 'a ', cursor: 2 })
  assert.equal(keyboard.keyValue('q', { uppercase: true }), 'Q')
})

test('keyboard utility has no password history or browser persistence', () => {
  assert.equal(/localStorage|sessionStorage|history/i.test(source), false)
})

console.log(`\n${passed} passed, 0 failed, ${passed} total`)
