import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

async function dataModule(relativePath, transform = value => value) {
  const source = transform(await readFile(new URL(relativePath, import.meta.url), 'utf8'))
  return import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}#${Math.random()}`)
}

const contextModule = await dataModule('../src/services/rock5aConnectionContext.js')
const coordinatorModule = await dataModule('../src/services/rock5aConnectionCoordinator.js', source => source.replace(
  "import { connectionContextToDevice } from './rock5aConnectionContext.js'",
  "const connectionContextToDevice = context => ({ ip: context.host, port: context.controlPort, audio_port: context.audioPort, token: context.token })",
))

test('手动 IP 和端口严格校验', () => {
  assert.equal(contextModule.isValidManualIp('192.168.1.42'), true)
  assert.equal(contextModule.isValidManualIp('192.168.001.42'), false)
  assert.equal(contextModule.isValidManualIp('999.1.1.1'), false)
  assert.throws(() => contextModule.createRock5aConnectionContext(
    { host: 'not-an-ip' },
    { discoverySource: 'MANUAL_IP', pageProtocol: 'http:' },
  ), error => error.code === 'INVALID_IP')
  assert.throws(() => contextModule.createRock5aConnectionContext(
    { host: '192.168.1.42', port: 70000 },
    { discoverySource: 'MANUAL_IP', pageProtocol: 'http:' },
  ), error => error.code === 'INVALID_PORT')
})

test('唯一上下文固定 8770 控制与 Assistant、8771 音频', () => {
  const context = contextModule.createRock5aConnectionContext(
    { id: 'rock-1', ip: '192.168.1.42', token: 'device-token' },
    { discoverySource: 'DIRECT_LAN', pageProtocol: 'http:' },
  )
  assert.equal(context.controlWsUrl, 'ws://192.168.1.42:8770')
  assert.equal(context.assistantWsUrl, context.controlWsUrl)
  assert.equal(context.audioWsUrl, 'ws://192.168.1.42:8771')
})

test('HTTPS 页面明确拒绝 ws 且不静默转换为 wss', () => {
  assert.throws(() => contextModule.createRock5aConnectionContext(
    { ip: '192.168.1.42' },
    { discoverySource: 'DIRECT_LAN', pageProtocol: 'https:' },
  ), error => error.code === 'HTTPS_WS_MIXED_CONTENT' && error.browserBlocked === true)
})

test('最近设备不保存 Token，诊断 URL 脱敏', () => {
  const values = new Map()
  const storage = { getItem: key => values.get(key), setItem: (key, value) => values.set(key, value) }
  const store = new contextModule.Rock5aConnectionContextStore({ storage })
  store.select(
    { host: '192.168.1.42', token: 'never-persist-me' },
    { discoverySource: 'MANUAL_IP', pageProtocol: 'http:' },
  )
  assert.doesNotMatch([...values.values()][0], /never-persist-me/)
  assert.equal(
    contextModule.redactConnectionUrl('ws://192.168.1.42:8770?token=never-log-me'),
    'ws://192.168.1.42:8770/?token=%5BREDACTED%5D',
  )
})

test('8770 和 8771 可达性均通过才允许手动连接', async () => {
  const opened = []
  class OpenSocket {
    constructor(url) { this.url = url; opened.push(url); queueMicrotask(() => this.onopen?.()) }
    close() {}
  }
  const context = contextModule.createRock5aConnectionContext(
    { host: '192.168.1.42' },
    { discoverySource: 'MANUAL_IP', pageProtocol: 'http:' },
  )
  const result = await contextModule.probeRock5aConnectionContext(context, { webSocketFactory: url => new OpenSocket(url) })
  assert.equal(result.ok, true)
  assert.equal(opened.length, 2)
  assert.match(opened[0], /:8770/)
  assert.match(opened[1], /:8771/)
})

test('三个服务使用同一上下文并在设备切换时按序整体切换', async () => {
  const events = []
  const store = { updateConnectionState: state => events.push(['state', state]) }
  const gesture = { connect: context => events.push(['gesture-connect', context]), disconnect: () => events.push(['gesture-disconnect']) }
  const voice = { connect: context => events.push(['voice-connect', context]), disconnect: () => events.push(['voice-disconnect']) }
  const coordinator = new coordinatorModule.Rock5aConnectionCoordinator({
    contextStore: store,
    gesture,
    voice,
    connectAssistant: async context => events.push(['assistant-connect', context]),
    disconnectAssistant: () => events.push(['assistant-disconnect']),
  })
  const first = contextModule.createRock5aConnectionContext({ ip: '192.168.1.42' }, { pageProtocol: 'http:' })
  const second = contextModule.createRock5aConnectionContext({ ip: '192.168.1.43' }, { pageProtocol: 'http:' })
  await coordinator.connect(first)
  await coordinator.connect(second)
  const secondConnections = events.filter(event => event[0].endsWith('-connect') && event[1] === second)
  assert.deepEqual(secondConnections.map(event => event[0]), ['gesture-connect', 'voice-connect', 'assistant-connect'])
  const switchDisconnects = events.slice(events.findIndex(event => event[0] === 'assistant-connect' && event[1] === first) + 1)
    .filter(event => event[0].endsWith('-disconnect')).map(event => event[0])
  assert.deepEqual(switchDisconnects.slice(0, 3), ['assistant-disconnect', 'voice-disconnect', 'gesture-disconnect'])
})
