import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')

async function loadModules() {
  const stateSource = await fs.readFile(path.join(root, 'src/utils/webTerminalState.js'), 'utf8')
  const stateUrl = `data:text/javascript;base64,${Buffer.from(stateSource).toString('base64')}`
  let serviceSource = await fs.readFile(path.join(root, 'src/services/webTerminalService.js'), 'utf8')
  serviceSource = serviceSource.replace(
    "from '../utils/webTerminalState.js'",
    `from ${JSON.stringify(stateUrl)}`
  )
  const serviceUrl = `data:text/javascript;base64,${Buffer.from(serviceSource).toString('base64')}`
  return { state: await import(stateUrl), service: await import(serviceUrl) }
}

const { state, service } = await loadModules()
let passed = 0

async function test(name, fn) {
  await fn()
  passed += 1
  console.log(`  ✓ ${name}`)
}

function jsonResponse(value, status = 200) {
  return { ok: status >= 200 && status < 300, status, json: async () => value }
}

await test('normalizes legacy and required build fields', () => {
  assert.deepEqual(state.normaliseBuildInfo({ version: '2.5', commit: 'abc' }), {
    appVersion: '2.5',
    gitCommit: 'abc',
    gitBranch: 'unknown',
    builtAt: '',
    buildMode: 'unknown',
  })
  assert.equal(
    state.compareBuilds({ gitCommit: 'abc' }, { gitCommit: 'def' }),
    'mismatch'
  )
  assert.equal(state.isCoreHealthReady({ status: 'degraded', control_ws: true }), false)
  assert.equal(state.isCoreHealthReady({ status: 'ready', control_ws: true }), false)
  assert.equal(state.isCoreHealthReady({ status: 'ready', control_ws: false }), false)
})

await test('polls health and bounded status endpoints', async () => {
  const paths = []
  const terminal = new service.WebTerminalService({
    fetch: async url => {
      paths.push(url)
      if (url.endsWith('/api/health')) return jsonResponse({ status: 'ready', control_ws: true, audio_ws: true, runtime_ready: true, core_ready: true })
      if (url.endsWith('/api/system/status')) return jsonResponse({ cpuPercent: 10 })
      if (url.endsWith('/api/system/version')) return jsonResponse({ gitCommit: 'abc' })
      if (url.endsWith('/api/network/status')) return jsonResponse({ ssid: 'lab' })
      throw new Error('unexpected')
    },
  })
  const snapshot = await terminal.pollOnce()
  assert.equal(snapshot.phase, 'ready')
  assert.equal(snapshot.system.cpuPercent, 10)
  assert.equal(paths.length, 4)
})

await test('moves through reconnecting and recovers automatically', async () => {
  let healthy = true
  const terminal = new service.WebTerminalService({
    fetch: async url => {
      if (url.endsWith('/api/health') && !healthy) {
        return jsonResponse({ status: 'offline', control_ws: false })
      }
      if (url.endsWith('/api/health')) {
        return jsonResponse({ status: 'ready', control_ws: true, audio_ws: true, runtime_ready: true, core_ready: true })
      }
      return jsonResponse({})
    },
  })
  await terminal.pollOnce()
  healthy = false
  await terminal.pollOnce()
  assert.equal(terminal.snapshot.phase, 'reconnecting')
  assert.equal(terminal.snapshot.backend.ok, false)
  healthy = true
  await terminal.pollOnce()
  assert.equal(terminal.snapshot.phase, 'ready')
  assert.equal(terminal.snapshot.consecutiveFailures, 0)
})

await test('HTTP 200 with offline core remains in startup state', async () => {
  const terminal = new service.WebTerminalService({
    fetch: async () => jsonResponse({ status: 'offline', control_ws: false }),
  })
  const snapshot = await terminal.pollOnce()
  assert.equal(snapshot.phase, 'starting')
  assert.equal(snapshot.backend.ok, false)
  assert.equal(snapshot.backend.error, 'core_offline')
})

await test('Wi-Fi password is sent only in the request body and never returned by the client', async () => {
  let captured
  const terminal = new service.WebTerminalService({
    fetch: async (url, options) => {
      captured = { url, options }
      return jsonResponse({ connected: true })
    },
  })
  const result = await terminal.connectWifi('safe-ssid', 'secret-value')
  assert.equal(result.password, undefined)
  assert.equal(JSON.parse(captured.options.body).password, 'secret-value')
  assert.equal(captured.url.endsWith('/api/network/connect'), true)
})

await test('Wi-Fi disconnect sends a typed empty object', async () => {
  let body
  const terminal = new service.WebTerminalService({
    fetch: async (_url, options) => {
      body = options.body
      return jsonResponse({ success: true })
    },
  })
  await terminal.disconnectWifi()
  assert.deepEqual(JSON.parse(body), {})
})

await test('default global fetch is bound to its host (no Illegal invocation)', async () => {
  // 复现 kiosk 现场: 未注入 options.fetch 时服务回退到 globalThis.fetch。
  // 原生 fetch 必须以 globalThis 为 this 调用, 否则浏览器抛
  // "TypeError: Illegal invocation"。这里用一个只在 this===globalThis 时
  // 才工作的 fetch 来模拟原生行为。
  const savedFetch = globalThis.fetch
  try {
    globalThis.fetch = function boundOnlyFetch() {
      if (this !== globalThis) {
        throw new TypeError('Illegal invocation')
      }
      return Promise.resolve(jsonResponse({ status: 'ready', control_ws: true, audio_ws: true, runtime_ready: true, core_ready: true }))
    }
    const terminal = new service.WebTerminalService({}) // 不注入 fetch, 走默认路径
    const snapshot = await terminal.pollOnce()
    assert.equal(snapshot.backend.ok, true)
    assert.equal(snapshot.backend.error, null)
    assert.notEqual(snapshot.backend.error, 'Illegal invocation')
  } finally {
    globalThis.fetch = savedFetch
  }
})

console.log(`\n${passed} passed, 0 failed, ${passed} total`)
