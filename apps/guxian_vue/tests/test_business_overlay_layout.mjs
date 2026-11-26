import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const here = path.dirname(fileURLToPath(import.meta.url))
const src = path.resolve(here, '..', 'src')
const read = relativePath => fs.readFileSync(path.join(src, relativePath), 'utf8')

const app = read('App.vue')
const terminalApp = read('TerminalApp.vue')
const overlay = read('components/layout/BusinessOverlayLayer.vue')
const terminalDock = read('components/TerminalStatusDock.vue')
const diagnostics = read('components/ConnectionDiagnostics.vue')
const cesiumScene = read('components/CesiumScene.vue')

test('business build owns one visible business title and terminal build owns none', () => {
  assert.match(app, /BusinessOverlayLayer/)
  assert.equal((overlay.match(/古贤水利枢纽水网/g) || []).length, 1)
  assert.doesNotMatch(terminalApp, /BusinessOverlayLayer|古贤水利枢纽水网/)
})

test('both lower-left components share the semantic stack in the required order', () => {
  const stackStart = app.indexOf('<BusinessOverlayLayer>')
  const dock = app.indexOf('<TerminalStatusDock', stackStart)
  const diagnosticsControl = app.indexOf('<ConnectionDiagnostics', stackStart)
  const stackEnd = app.indexOf('</BusinessOverlayLayer>', stackStart)

  assert.ok(stackStart >= 0 && dock > stackStart && diagnosticsControl > dock && stackEnd > diagnosticsControl)
  assert.match(app, /#bottom-left-top/)
  assert.match(app, /#bottom-left-bottom/)
  assert.match(overlay, /class="overlay-bottom-left-stack"/)
})

test('lower-left stack uses flow layout and semantic spacing variables', () => {
  assert.match(overlay, /--overlay-edge-gap:/)
  assert.match(overlay, /--overlay-item-gap:/)
  assert.match(overlay, /--overlay-title-z:/)
  assert.match(overlay, /--overlay-panel-z:/)
  assert.match(overlay, /--overlay-modal-z:/)
  assert.match(overlay, /--overlay-bottom-safe-area:/)
  assert.match(overlay, /\.overlay-bottom-left-stack\s*\{[^}]*display:\s*flex;/s)
  assert.match(overlay, /\.overlay-bottom-left-stack\s*\{[^}]*flex-direction:\s*column;/s)
  assert.match(overlay, /\.overlay-bottom-left-stack\s*\{[^}]*gap:\s*var\(--overlay-item-gap\);/s)
  assert.match(overlay, /max-height:\s*calc\(100dvh/s)
})

test('overlay passes Cesium pointer input through except for interactive children', () => {
  assert.match(overlay, /\.business-overlay-layer\s*\{[^}]*pointer-events:\s*none;/s)
  assert.match(overlay, /\.overlay-item\s*\{[^}]*pointer-events:\s*auto;/s)
  assert.match(overlay, /\.business-screen-title\s*\{[^}]*pointer-events:\s*none;/s)
})

test('stack children no longer own conflicting viewport coordinates', () => {
  for (const [name, source] of [['TerminalStatusDock', terminalDock], ['ConnectionDiagnostics', diagnostics]]) {
    assert.doesNotMatch(source, /position:\s*fixed/ , `${name} must be positioned by the stack`)
    assert.doesNotMatch(source, /\bbottom:\s*\d+px/, `${name} must not guess another component height`)
    assert.doesNotMatch(source, /\bleft:\s*\d+px/, `${name} must not own the viewport edge`)
  }
  assert.match(terminalDock, /return \{ collapsed: true \}/)
  assert.match(diagnostics, /width:\s*fit-content/)
})

test('responsive title remains centered and is never hidden', () => {
  assert.match(overlay, /left:\s*50%/)
  assert.match(overlay, /transform:\s*translateX\(-50%\)/)
  assert.match(overlay, /font-size:\s*clamp\(22px,\s*2vw,\s*38px\)/)
  assert.match(overlay, /white-space:\s*nowrap/)
  assert.doesNotMatch(overlay, /\.business-screen-title[^}]*display:\s*none/s)
})

test('required screen sizes and zoom levels keep title clear of the toolbar', () => {
  assert.match(cesiumScene, /@media \(max-width:\s*1400px\)[\s\S]*?\.top-buttons-container\s*\{[^}]*top:\s*58px;/)

  const screens = [[1920, 1080], [2560, 1440], [1366, 768]]
  const zoomLevels = [0.9, 1, 1.25]
  for (const [physicalWidth] of screens) {
    for (const zoom of zoomLevels) {
      const viewportWidth = physicalWidth / zoom
      if (viewportWidth <= 1400) continue // toolbar moves below the title

      const toolbarCenterGap = viewportWidth - 1150
      const fontSize = Math.min(38, Math.max(22, viewportWidth * 0.02))
      const titlePadding = Math.min(42, Math.max(22, viewportWidth * 0.022)) * 2
      const estimatedTitleWidth = (fontSize * 8) + titlePadding
      assert.ok(
        toolbarCenterGap >= estimatedTitleWidth,
        `${physicalWidth}px at ${zoom * 100}% leaves ${toolbarCenterGap}px for a ${estimatedTitleWidth}px title`,
      )
    }
  }
})
