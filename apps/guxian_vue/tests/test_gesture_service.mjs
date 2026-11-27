/**
 * Focused interaction tests for GestureService.
 *
 * Run:
 *   node --experimental-vm-modules guxian_vue/tests/test_gesture_service.mjs
 */

import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import path from 'node:path'
import vm from 'node:vm'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))

class FakeSession {
  constructor() {
    this.status = { control: 'offline', audio: 'idle' }
    this.controlWs = null
    this.connectCalls = []
    this.releaseCalls = []
    this.listeners = new Map()
  }

  subscribe(event, callback) {
    if (!this.listeners.has(event)) this.listeners.set(event, new Set())
    this.listeners.get(event).add(callback)
    return () => this.listeners.get(event)?.delete(callback)
  }

  connect(device, consumer) {
    this.connectCalls.push({ device, consumer })
    return this.status
  }

  release(consumer) {
    this.releaseCalls.push(consumer)
  }
}

class FakeMouseEvent {
  constructor(type, options = {}) {
    this.type = type
    Object.assign(this, options)
  }
}

async function loadGestureService() {
  const session = new FakeSession()
  const cursor = { style: { pointerEvents: '' } }
  const document = {
    body: {},
    documentElement: {},
    getElementById: () => null,
    querySelector: selector => selector === '.virtual-cursor' ? cursor : null,
    querySelectorAll: () => [],
    elementFromPoint: () => null,
  }
  const window = {
    innerWidth: 1280,
    innerHeight: 720,
    getComputedStyle: () => ({ overflowY: 'visible' }),
    scrollBy: () => {},
  }
  const context = vm.createContext({
    console,
    Date,
    Math,
    Set,
    Array,
    Boolean,
    Number,
    parseFloat,
    setTimeout,
    clearTimeout,
    window,
    document,
    MouseEvent: FakeMouseEvent,
  })
  context.globalThis = context

  class Cartesian3 {
    static normalize(value) { return value }
  }
  const cesiumModule = new vm.SyntheticModule(
    ['Cartesian3'],
    function initialize() { this.setExport('Cartesian3', Cartesian3) },
    { context }
  )
  const sessionModule = new vm.SyntheticModule(
    ['getRock5aDeviceSession'],
    function initialize() {
      this.setExport('getRock5aDeviceSession', () => session)
    },
    { context }
  )
  const connectionContextModule = new vm.SyntheticModule(
    ['connectionContextToDevice'],
    function initialize() {
      this.setExport('connectionContextToDevice', value => value)
    },
    { context }
  )

  const sourcePath = path.join(__dirname, '..', 'src', 'services', 'gestureService.js')
  const source = await fs.readFile(sourcePath, 'utf8')
  const module = new vm.SourceTextModule(source, {
    context,
    identifier: sourcePath,
  })
  await module.link(specifier => {
    if (specifier === 'cesium') return cesiumModule
    if (specifier === './rock5aDeviceSession.js') return sessionModule
    if (specifier === './rock5aConnectionContext.js') return connectionContextModule
    throw new Error(`Unexpected import: ${specifier}`)
  })
  await module.evaluate()

  return {
    GestureService: module.namespace.GestureService,
    document,
    session,
    window,
  }
}

let passed = 0
let failed = 0

async function test(name, fn) {
  try {
    await fn()
    passed += 1
    console.log(`  ✓ ${name}`)
  } catch (error) {
    failed += 1
    console.log(`  ✗ ${name}`)
    console.log(`    ${error.stack || error.message}`)
  }
}

const loaded = await loadGestureService()
const { GestureService, document, session } = loaded

console.log('\nGestureService session API:')

await test('connect forwards the complete discovered device', () => {
  const service = new GestureService()
  const device = {
    ip: '192.168.1.42',
    port: 8770,
    audio_port: 8771,
    token: 'pair-token',
    device_id: 'rock5a-01',
  }
  service.connect(device)
  assert.equal(session.connectCalls.at(-1).device, device)
  assert.equal(session.connectCalls.at(-1).consumer, 'gesture-service')
  service.disconnect()
})

await test('connectPrimary remains a compatibility wrapper', () => {
  const service = new GestureService()
  service.connectPrimary('10.0.0.8')
  assert.equal(session.connectCalls.at(-1).device.ip, '10.0.0.8')
  assert.equal(session.connectCalls.at(-1).device.port, 8770)
  service.disconnect()
})

await test('gesture and action registrations return idempotent unsubscribe functions', () => {
  const service = new GestureService()
  const gestureCallback = () => {}
  const actionCallback = () => {}
  const offGesture = service.onGesture(gestureCallback)
  const offAction = service.onAction(actionCallback)
  service.onAction(actionCallback)
  assert.equal(typeof offGesture, 'function')
  assert.equal(typeof offAction, 'function')
  assert.equal(service._actionCbs.length, 1)
  offGesture()
  offGesture()
  offAction()
  offAction()
  assert.equal(service._gestureCb, null)
  assert.equal(service._actionCbs.length, 0)
  service.disconnect()
})

console.log('\nGestureService human interaction edges:')

await test('v2 user-mirror coordinates are not flipped twice while legacy coordinates remain compatible', () => {
  const service = new GestureService()
  // 光标灵敏度增益(POINTER_GAIN=1/0.4)让手部只需要摄像头画面中央40%范围
  // (0.3~0.7)就能覆盖满屏，超出这个范围会被 clamp 到屏幕边界。用 0.4（仍在
  // 有效范围内）而不是 0.25（已落在 clamp 区，测不出映射公式本身）来验证
  // 围绕中心0.5按增益放大后的结果，而不是原始 1:1 线性映射。
  assert.equal(service._screenX(0.4, 'user_mirror'), 1280 * (0.5 + (0.4 - 0.5) / 0.4))
  assert.equal(service._screenX(0.4, undefined), 1280 * (0.5 + (0.6 - 0.5) / 0.4))
})

await test('held pinch clicks once and rearms only after release', () => {
  const service = new GestureService()
  service._neutralRequired = false
  service._pinchArmed = true
  let clicks = 0
  service._triggerClick = () => { clicks += 1 }
  service._handleAction(2)
  service._handleAction(2)
  service._handleAction(2)
  assert.equal(clicks, 1)
  service._handleAction(1)
  service._lastClickTime = 0
  service._handleAction(2)
  assert.equal(clicks, 2)
  service.cancelPendingGesture('test-cleanup')
})

await test('one pinch dispatches exactly one click event to the visible target', () => {
  const service = new GestureService()
  let nativeClicks = 0
  let focusCount = 0
  const events = []
  const target = {
    tagName: 'BUTTON',
    className: 'action-btn',
    id: 'run',
    classList: { contains: () => false },
    closest: selector => selector === '.el-select' ? null : target,
    querySelector: () => null,
    focus: () => { focusCount += 1 },
    click: () => { nativeClicks += 1 },
    dispatchEvent: event => { events.push(event.type); return true },
  }
  document.elementFromPoint = () => target
  service._triggerClick(320, 240)
  assert.equal(focusCount, 1)
  assert.equal(nativeClicks, 0)
  assert.deepEqual(events, ['click'])
  service.disconnect()
  document.elementFromPoint = () => null
})

await test('losing both hands beyond grace cancels timers and hover without relocking control', () => {
  const service = new GestureService()
  service._controlEnabled = true
  service._neutralRequired = false
  service._isCursorActive = true
  service._gestureTimer = setTimeout(() => {}, 10000)
  service._lastHoveredEl = { dispatchEvent: () => true }
  service._handleMessage({
    control_enabled: true,
    primary_hand: 'right',
    right: { gesture: '无', x: 0.5, y: 0.5, is_active: false },
    left: { gesture: '无', x: 0.5, y: 0.5, is_active: false },
  })
  assert.notEqual(service._gestureTimer, null) // a transient lost frame preserves the hold
  service._handLostSince = Date.now() - service._handLostGraceMs - 1
  service._handleMessage({ control_enabled: true,
    right: { gesture: '无', x: 0.5, y: 0.5, is_active: false },
    left: { gesture: '无', x: 0.5, y: 0.5, is_active: false } })
  assert.equal(service._gestureTimer, null)
  assert.equal(service._lastHoveredEl, null)
  assert.equal(service._neutralRequired, false)
  assert.equal(service._isCursorActive, false)
  service.disconnect()
})

await test('active alternate hand remains usable when the preferred hand leaves', () => {
  const service = new GestureService()
  service._controlEnabled = true
  service._neutralRequired = false
  let lastGesture = null
  service.onGesture(payload => { lastGesture = payload })
  service._handleMessage({
    control_enabled: true,
    primary_hand: 'right',
    right: { gesture: '无', x: 0.5, y: 0.5, is_active: false },
    left: { gesture: '张开手掌', x: 0.25, y: 0.5, is_active: true },
  })
  assert.equal(lastGesture.code, 1)
  service.disconnect()
})

await test('real hand transport metadata reaches the existing gesture callback', () => {
  const service = new GestureService()
  service._controlEnabled = true
  service._neutralRequired = false
  let lastGesture = null
  service.onGesture(payload => { lastGesture = payload })
  service._handleMessage({
    control_enabled: true,
    primary_hand: 'right',
    gesture_name: '张开手掌',
    stable_track_id: 17,
    handedness: 'right',
    timestamp: 1800000000000,
    right: { gesture: '张开手掌', x: 0.25, y: 0.5, is_active: true, confidence: 0.91 },
  })
  assert.equal(lastGesture.gestureName, '张开手掌')
  assert.equal(lastGesture.stableTrackId, 17)
  assert.equal(lastGesture.handedness, 'right')
  assert.equal(lastGesture.confidence, 0.91)
  assert.equal(lastGesture.timestamp, 1800000000000)
  assert.equal(lastGesture.pointerActive, true)
  service.disconnect()
})

await test('legacy five maps to open-palm movement, not scroll', () => {
  const service = new GestureService()
  service._controlEnabled = true
  service._neutralRequired = false
  let code = null
  service.onGesture(payload => { code = payload.code })
  service._handleMessage({
    control_enabled: true,
    right: { gesture: 'five', x: 0.5, y: 0.5, is_active: true },
  })
  assert.equal(code, 1)
  service.disconnect()
})

await test('legacy control gestures use deliberate enable/disable holds', () => {
  const service = new GestureService()
  service._updateLegacyControl('thumbs_up', 0)
  service._updateLegacyControl('thumbs_up', 299)
  assert.equal(service.controlEnabled, false)
  service._updateLegacyControl('thumbs_up', 301)
  assert.equal(service.controlEnabled, true)
  service._updateLegacyControl('peace', 400)
  service._updateLegacyControl('peace', 1399)
  assert.equal(service.controlEnabled, true)
  service._updateLegacyControl('peace', 1401)
  assert.equal(service.controlEnabled, false)
  service.disconnect()
})

await test('OK emits one confirm action and never toggles voice implicitly', () => {
  const service = new GestureService()
  const actions = []
  service.onAction(action => actions.push(action))
  service._handleAction(8)
  service._handleAction(8)
  assert.deepEqual(actions, ['confirm'])
  service.cancelPendingGesture('test-cleanup')
})

await test('two-hand exit requires a hold and fires only once', async () => {
  const service = new GestureService()
  const actions = []
  service._controlEnabled = true
  service._lastCombinedGesture = 'exit_system'
  service._exitHoldMs = 5
  service.onAction(action => actions.push(action))
  service._handleCombinedAction(10, 'exit_system')
  service._handleCombinedAction(10, 'exit_system')
  await new Promise(resolve => setTimeout(resolve, 15))
  service._handleCombinedAction(10, 'exit_system')
  assert.deepEqual(actions, ['exit_system'])
  service.disconnect()
})

await test('leaving two-hand exit before the hold cancels it', async () => {
  const service = new GestureService()
  const actions = []
  service._controlEnabled = true
  service._lastCombinedGesture = 'exit_system'
  service._exitHoldMs = 5
  service.onAction(action => actions.push(action))
  service._handleCombinedAction(10, 'exit_system')
  service._resetCombinedState()
  await new Promise(resolve => setTimeout(resolve, 15))
  assert.deepEqual(actions, [])
  service.disconnect()
})

await test('confidence tiers reject noise, keep tracking, and allow high-confidence actions', () => {
  const service = new GestureService()
  service._controlEnabled = true
  service._neutralRequired = false
  service._pinchArmed = true
  let clicks = 0
  let lastGesture = null
  const actions = []
  service._triggerClick = () => { clicks += 1 }
  service.onGesture(payload => { lastGesture = payload })
  service.onAction(action => actions.push(action))

  service._handleMessage({
    control_enabled: true,
    right: { gesture: 'pinch', x: 0.5, y: 0.5, is_active: true, confidence: 0.55 },
  })
  assert.equal(lastGesture.code, 1)
  assert.equal(lastGesture.confidenceTier, 'tracking')
  assert.equal(clicks, 0)
  assert.equal(actions.includes('gesture_low_confidence'), true)

  service._handleMessage({
    control_enabled: true,
    right: { gesture: 'pinch', x: 0.5, y: 0.5, is_active: true, confidence: 0.9 },
  })
  assert.equal(clicks, 1)

  // 同一次持续捏合的置信度短暂波动不能解除点击锁，否则恢复后会重复点击。
  service._handleMessage({
    control_enabled: true,
    right: { gesture: 'pinch', x: 0.5, y: 0.5, is_active: true, confidence: 0.55 },
  })
  service._handleMessage({
    control_enabled: true,
    right: { gesture: 'pinch', x: 0.5, y: 0.5, is_active: true, confidence: 0.9 },
  })
  assert.equal(clicks, 1)

  service._handleMessage({
    control_enabled: true,
    right: { gesture: 'pinch', x: 0.5, y: 0.5, is_active: true, confidence: 0.2 },
  })
  service._handLostSince = Date.now() - service._handLostGraceMs - 1
  service._handleMessage({ control_enabled: true,
    right: { gesture: 'pinch', x: 0.5, y: 0.5, is_active: true, confidence: 0.2 } })
  assert.equal(lastGesture.code, 0)
  assert.equal(clicks, 1)
  service.disconnect()
})

await test('neutral rearm accepts only a real open palm, not a downgraded low-confidence action', () => {
  const service = new GestureService()
  service._controlEnabled = true
  service._neutralRequired = true
  service._pinchArmed = false // explicit legacy neutral-state fixture
  service._neutralSince = Date.now() - 1000

  service._handleMessage({
    control_enabled: true,
    right: { gesture: 'pinch', x: 0.5, y: 0.5, is_active: true, confidence: 0.6 },
  })
  assert.equal(service._neutralRequired, true)
  assert.equal(service._pinchArmed, false)

  service._neutralSince = Date.now() - 1000
  service._handleMessage({
    control_enabled: true,
    right: { gesture: 'open_palm', x: 0.5, y: 0.5, is_active: true, confidence: 0.8 },
  })
  assert.equal(service._neutralRequired, false)
  assert.equal(service._pinchArmed, true)
  service.disconnect()
})

await test('critical combined gesture requires confidence from both hands', async () => {
  const service = new GestureService()
  const actions = []
  service._controlEnabled = true
  service._neutralRequired = false
  service._exitHoldMs = 5
  service.onAction(action => actions.push(action))
  service._handleMessage({
    control_enabled: true,
    combined: 'exit_system',
    right: { gesture: '握拳', x: 0.4, y: 0.5, is_active: true, confidence: 0.9 },
    left: { gesture: '握拳', x: 0.6, y: 0.5, is_active: true, confidence: 0.75 },
  })
  await new Promise(resolve => setTimeout(resolve, 15))
  assert.equal(actions.includes('exit_system'), false)
  assert.equal(service.combinedGesture, 'none')
  service.disconnect()
})

await test('scale drag dwells before lock and cancels when one hand is lost', async () => {
  const service = new GestureService()
  const actions = []
  service._controlEnabled = true
  service._neutralRequired = false
  service._scaleDragDwellMs = 5
  service.onAction(action => actions.push(action))
  const payload = {
    control_enabled: true,
    combined: 'scale_drag',
    right: { gesture: '捏合', x: 0.35, y: 0.5, is_active: true, confidence: 0.9 },
    left: { gesture: '捏合', x: 0.65, y: 0.5, is_active: true, confidence: 0.9 },
  }
  service._handleMessage(payload)
  assert.equal(actions.includes('scale_drag'), false)
  assert.equal(actions.includes('scale_drag_arming'), true)
  await new Promise(resolve => setTimeout(resolve, 10))
  service._handleMessage(payload)
  assert.equal(actions.includes('scale_drag'), true)
  assert.equal(service._scaleDragLocked, true)

  service._handleMessage({
    ...payload,
    left: { gesture: '无', x: 0.65, y: 0.5, is_active: false, confidence: 0 },
  })
  assert.equal(service._scaleDragLocked, false)
  assert.equal(service.combinedGesture, 'none')
  assert.equal(actions.includes('scale_drag_ended'), true)
  service.disconnect()
})

await test('3D intent uses normalized deadzones, dwell, and minimum mode lock', () => {
  const service = new GestureService()
  service._twoHandModeDwellMs = 10
  service._twoHandModeMinLockMs = 30
  const jitter = service._normalizedTwoHandIntent(1.004, 0.5, 0.5)
  assert.equal(jitter.scale, 0)
  assert.equal(jitter.rotate, 0)
  assert.equal(jitter.tilt, 0)

  assert.equal(service._updateTwoHandMode({ scale: 2, rotate: 0, tilt: 0 }, 0), 'idle')
  assert.equal(service._updateTwoHandMode({ scale: 2, rotate: 0, tilt: 0 }, 11), 'scale')
  assert.equal(service._updateTwoHandMode({ scale: 0, rotate: 5, tilt: 0 }, 20), 'scale')
  assert.equal(service._updateTwoHandMode({ scale: 0, rotate: 5, tilt: 0 }, 45), 'scale')
  assert.equal(service._updateTwoHandMode({ scale: 0, rotate: 5, tilt: 0 }, 56), 'rotate')
  service.disconnect()
})

await test('3D rotate uses the Cesium camera rotation API instead of assigning read-only heading', () => {
  const service = new GestureService()
  const views = []
  service._cesiumViewer = {
    camera: {
      positionCartographic: { height: 420000 },
      position: {},
      heading: 0.25,
      pitch: -1.1,
      roll: 0,
      setView: options => views.push(options),
    },
  }
  service._cesium3DEnabled = true
  service._twoHandMode = 'rotate'
  service._lastScaleDist = 200
  service._midInited = true
  service._lastMidX = 500
  service._lastMidY = 360

  service._handleScaleDragContinuous(650, 360, 450, 360)

  assert.equal(views.length, 1)
  assert.ok(views[0].orientation.heading > 0.25)
  assert.equal(views[0].orientation.pitch, -1.1)
  assert.equal(views[0].destination, service._cesiumViewer.camera.position)
  service.disconnect()
})

await test('scrolling a non-scrollable region emits feedback instead of moving the page', () => {
  const service = new GestureService()
  const actions = []
  let windowScrolls = 0
  const target = {
    scrollHeight: 100,
    clientHeight: 100,
    scrollTop: 0,
    parentElement: document.body,
  }
  document.documentElement.scrollHeight = 720
  document.documentElement.clientHeight = 720
  document.documentElement.scrollTop = 0
  document.elementFromPoint = () => target
  loaded.window.scrollBy = () => { windowScrolls += 1 }
  service.onAction(action => actions.push(action))

  assert.equal(service._scrollAtPoint(100, 100, 40), false)
  assert.equal(service._scrollAtPoint(100, 100, 40), false)
  assert.equal(windowScrolls, 0)
  assert.equal(actions.filter(action => action === 'scroll_unavailable').length, 1)
  service.disconnect()
  document.elementFromPoint = () => null
})

await test('pinch on the registered Cesium canvas runs the map click handler, not a DOM click', () => {
  const service = new GestureService()
  const events = []
  const canvas = {
    tagName: 'CANVAS', className: '', id: '',
    closest: () => null,
    focus: () => {},
    dispatchEvent: event => { events.push(event.type); return true },
  }
  const calls = []
  const unregister = service.registerClickTarget(canvas, call => calls.push(call))
  document.elementFromPoint = () => canvas
  service._triggerClick(812, 431)
  assert.deepEqual(calls.map(({ clientX, clientY, target }) => [clientX, clientY, target]), [[812, 431, canvas]])
  assert.deepEqual(events, [], 'Cesium ignores DOM click; no synthetic event may be sent instead')

  unregister()
  service._triggerClick(812, 431)
  assert.equal(calls.length, 1)
  assert.deepEqual(events, ['click'])
  service.disconnect()
  document.elementFromPoint = () => null
})

await test('HTML buttons over the map still receive exactly one DOM click', () => {
  const service = new GestureService()
  const canvas = { tagName: 'CANVAS', closest: () => null, dispatchEvent: () => true }
  const mapCalls = []
  service.registerClickTarget(canvas, call => mapCalls.push(call))
  const events = []
  const button = {
    tagName: 'BUTTON', className: 'action-btn', id: 'unlock',
    classList: { contains: () => false },
    closest: selector => selector === '.el-select' ? null : button,
    querySelector: () => null,
    focus: () => {},
    dispatchEvent: event => { events.push([event.type, event.clientX, event.clientY, event.bubbles]); return true },
  }
  document.elementFromPoint = () => button
  service._triggerClick(100, 200)
  assert.deepEqual(events, [['click', 100, 200, true]])
  assert.equal(mapCalls.length, 0)
  service.disconnect()
  document.elementFromPoint = () => null
})

await test('a throwing map handler does not break later clicks', () => {
  const service = new GestureService()
  const canvas = { tagName: 'CANVAS', closest: () => null, dispatchEvent: () => true }
  let calls = 0
  service.registerClickTarget(canvas, () => { calls += 1; throw new Error('pick failed') })
  document.elementFromPoint = () => canvas
  const warn = console.warn
  console.warn = () => {}
  try {
    service._triggerClick(1, 1)
    service._triggerClick(1, 1)
  } finally {
    console.warn = warn
  }
  assert.equal(calls, 2)
  service.disconnect()
  document.elementFromPoint = () => null
})

console.log(`\n${passed} passed, ${failed} failed, ${passed + failed} total`)
if (failed > 0) process.exit(1)
