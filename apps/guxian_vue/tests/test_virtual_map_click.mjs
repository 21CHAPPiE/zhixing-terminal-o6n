/**
 * 虚拟光标点击地图对象 + 悬停卡片数据同源 + 终端卡片 IP 不拆行。
 *
 * Run: node --test tests/test_virtual_map_click.mjs
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'

const read = path => readFile(new URL(`../src/${path}`, import.meta.url), 'utf8')
const cesiumScene = await read('components/CesiumScene.vue')
const app = await read('App.vue')
const overlay = await read('components/ReservoirTargetOverlay.vue')
const dock = await read('components/TerminalStatusDock.vue')

async function importModule(relativePath) {
  // Inline relative imports so the ESM sources load without a bundler.
  const seen = new Map()
  async function toDataUri(url) {
    if (seen.has(url)) return seen.get(url)
    let source = await readFile(new URL(url), 'utf8')
    for (const [, child] of source.matchAll(/from\s+['"](\.[^'"]+)['"]/g)) {
      const childUri = await toDataUri(new URL(child, url).href)
      source = source.replaceAll(`'${child}'`, `'${childUri}'`).replaceAll(`"${child}"`, `'${childUri}'`)
    }
    const uri = `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`
    seen.set(url, uri)
    return uri
  }
  return import(await toDataUri(new URL(relativePath, import.meta.url).href))
}

function methodSource(name, nextName) {
  const start = cesiumScene.indexOf(`    ${name}(`)
  const end = cesiumScene.indexOf(`    ${nextName}(`, start)
  assert.ok(start > 0 && end > start, `${name} not found`)
  const text = cesiumScene.slice(start, end).trim().replace(/,\s*$/, '')
  const paramsEnd = text.indexOf(') {')
  return [text.slice(text.indexOf('(') + 1, paramsEnd), text.slice(paramsEnd + 3, text.lastIndexOf('}'))]
}

function loadSimulateMapClick(Cesium) {
  const [params, body] = methodSource('simulateMapClick', 'handleMapPick')
  // eslint-disable-next-line no-new-func
  return new Function('Cesium', `return function (${params}) {${body}}`)(Cesium)
}

class Cartesian2 { constructor(x, y) { this.x = x; this.y = y } }
const Cesium = { Cartesian2, defined: value => value !== undefined && value !== null }

function fakeScene({ pickResult = undefined } = {}) {
  const picks = []
  const handled = []
  const reservoirEntity = { id: 'h8', name: '薛峰水库', monitoItems: { data: { categories: 'regulating' } } }
  const scene = {
    reservoirRegistry: { 'xuefeng:reservoir': { key: 'xuefeng:reservoir', entity: reservoirEntity } },
    getCesiumViewer: () => ({
      scene: {
        canvas: { getBoundingClientRect: () => ({ left: 40, top: 60 }) },
        pick: position => { picks.push(position); return pickResult },
      },
    }),
    handleMapPick: pick => handled.push(pick),
  }
  scene.simulateMapClick = loadSimulateMapClick(Cesium).bind(scene)
  return { scene, picks, handled, reservoirEntity }
}

test('real mouse LEFT_CLICK and the gesture click share one pick/select path', () => {
  assert.match(cesiumScene, /setInputAction\(\(movement\) => \{\s*this\.handleMapPick\(viewer\.scene\.pick\(movement\.position\)\)\s*\}, Cesium\.ScreenSpaceEventType\.LEFT_CLICK\)/)
  const [, body] = methodSource('simulateMapClick', 'handleMapPick')
  assert.match(body, /this\.handleMapPick\(pick\)/)
  assert.match(body, /viewer\.scene\.pick\(position\)/)
})

test('gesture click picks at canvas coordinates, like a mouse click at that point', () => {
  const picked = { id: { monitoItems: { data: { categories: 'reservoir' } } } }
  const { scene, picks, handled } = fakeScene({ pickResult: picked })
  const result = scene.simulateMapClick(840, 460)
  assert.deepEqual([picks[0].x, picks[0].y], [800, 400])
  assert.ok(picks[0] instanceof Cartesian2)
  assert.deepEqual(handled, [picked])
  assert.deepEqual(result, { handled: true, picked: true, usedTarget: false })
})

test('a snapped reservoir is selected even if the exact pixel misses its icon', () => {
  const { scene, handled, reservoirEntity } = fakeScene({ pickResult: undefined })
  const result = scene.simulateMapClick(840, 460, { targetKey: 'xuefeng:reservoir' })
  assert.equal(handled[0].id, reservoirEntity)
  assert.deepEqual(result, { handled: true, picked: false, usedTarget: true })
})

test('empty map without a hovered target behaves like clicking empty map', () => {
  const { scene, handled } = fakeScene({ pickResult: undefined })
  scene.simulateMapClick(10, 10)
  assert.deepEqual(handled, [undefined])
})

test('App registers the map canvas and clicks where the (snapped) cursor is drawn', () => {
  assert.match(app, /registerClickTarget\(canvas,/)
  assert.match(app, /const x = hover \? this\.cursorX : clientX/)
  assert.match(app, /simulateMapClick\(x, y, \{ targetKey: hover \? hover\.key : '' \}\)/)
  assert.match(app, /if \(this\._unregisterMapClick\) this\._unregisterMapClick\(\)/)
})

test('hover card and the voice context use the same card data', async () => {
  const { reservoirCardData } = await importModule('../src/services/reservoirCardData.js')
  const { createReservoirTargetContext } = await importModule('../src/services/multimodalContext.js')
  const target = {
    key: 'xuefeng:reservoir', objectId: 'h8', entityId: 'e-8', businessId: 'xuefeng', displayName: '薛峰水库',
    data: { sourceLevel: 'public_basic_with_demo_levels', snapshot: { level: 912.98, inflow: 167, outflow: 146 } },
  }
  const card = reservoirCardData(target)
  assert.deepEqual(card, {
    name: '薛峰水库', status: '暂无结构化预警', level: 912.98, levelUnit: 'm', inflow: 167, inflowUnit: 'm³/s',
    levelText: '912.98 m', inflowText: '167 m³/s', dataSource: '演示数据', isDemo: true,
  })
  const context = createReservoirTargetContext(target)
  assert.deepEqual(context.card, card)
  assert.equal(context.objectId, 'h8')
  assert.equal(context.objectType, 'reservoir')
  assert.equal(reservoirCardData({ name: 'X', data: {} }).levelText, '暂无实时数据')
  assert.match(overlay, /reservoirCardData\(this\.target\)/)
  assert.match(overlay, /\{\{ card\.levelText \}\}[\s\S]*\{\{ card\.inflowText \}\}[\s\S]*\{\{ card\.dataSource \}\}/)
})

test('terminal card never splits the IP across lines', () => {
  assert.doesNotMatch(dock, /word-break:\s*break-all/)
  assert.match(dock, /<span v-if="endpointIp" class="endpoint-ip">· \{\{ endpointIp \}\}<\/span>/)
  assert.match(dock, /\.terminal-endpoint \{[^}]*flex-wrap: wrap;[^}]*height: 18px;[^}]*overflow: hidden;/s)
  assert.match(dock, /\.endpoint-ip \{[^}]*flex: 0 0 auto;[^}]*white-space: nowrap;/s)
  assert.match(dock, /\.endpoint-name \{[^}]*text-overflow: ellipsis;[^}]*white-space: nowrap;/s)
})

function loadSceneMethod(name, nextName, CesiumImpl) {
  const [params, body] = methodSource(name, nextName)
  // eslint-disable-next-line no-new-func
  return new Function('Cesium', `return function (${params}) {${body}}`)(CesiumImpl)
}

test('reservoir icon styles are rewritten only when hover/lock state changes', () => {
  let writes = 0
  const entity = () => {
    const holder = {}
    for (const part of ['point', 'billboard', 'label']) {
      holder[part] = new Proxy({}, { set(target, key, value) { writes += 1; target[key] = value; return true } })
    }
    return holder
  }
  const scene = {
    reservoirRegistry: {
      'xuefeng:reservoir': { key: 'xuefeng:reservoir', entity: entity(), color: '#00BFFF' },
      'guxian:reservoir': { key: 'guxian:reservoir', entity: entity(), color: '#00BFFF' },
    },
  }
  const CesiumColors = { Color: { fromCssColorString: value => ({ css: value }) } }
  scene.setReservoirInteractionState = loadSceneMethod('setReservoirInteractionState', '_assistantError', CesiumColors).bind(scene)
  const xuefeng = { key: 'xuefeng:reservoir' }

  scene.setReservoirInteractionState(xuefeng, { hovered: true })
  const perChange = writes
  assert.equal(perChange, 6, 'two entities x point/billboard/label')
  for (let i = 0; i < 30; i += 1) scene.setReservoirInteractionState(xuefeng, { hovered: true })
  assert.equal(writes, perChange, 'identical per-frame calls must not touch Cesium entities')

  scene.setReservoirInteractionState(xuefeng, { hovered: true, locked: true, selectedTarget: xuefeng })
  assert.equal(writes, 2 * perChange, 'locking restyles once')
  assert.equal(scene.reservoirRegistry['xuefeng:reservoir'].entity.point.pixelSize, 22)
  scene.setReservoirInteractionState(null, { hovered: false })
  assert.equal(writes, 3 * perChange, 'leaving restyles once')
  assert.equal(scene.reservoirRegistry['xuefeng:reservoir'].entity.point.pixelSize, 14)
})

test('performance overlay only exists with ?debug=1', () => {
  assert.match(app, /<div v-if="perfOverlayVisible" class="dashboard-perf-overlay">/)
  assert.match(app, /perfOverlayVisible: \/\[\?&\]debug=1\(\?:&\|#\|\$\)\/\.test\(/)
  assert.match(app, /if \(this\.perfOverlayVisible\) this\._startPerfOverlay\(\)/)
  assert.match(app, /if \(this\._perfRaf\) cancelAnimationFrame\(this\._perfRaf\)/)
  assert.match(app, /\.dashboard-perf-overlay \{[^}]*pointer-events: none;/s)
})
