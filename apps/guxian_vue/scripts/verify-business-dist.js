const fs = require('fs')
const path = require('path')

const root = path.resolve(__dirname, '..')
const dist = path.resolve(process.argv[2] || path.join(root, 'dist'))
const infoPath = path.join(dist, 'build-info.json')
const requiredActions = [
  'cesium.selectObject',
  'ui.openPanel',
  'flood.runAnalysis',
  'flood.showRange',
  'ui.clearAnalysis',
]

function fail(message) {
  process.stderr.write(`business-dist verification failed: ${message}\n`)
  process.exit(1)
}

function filesBelow(directory) {
  return fs.readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const target = path.join(directory, entry.name)
    return entry.isDirectory() ? filesBelow(target) : [target]
  })
}

if (!fs.existsSync(path.join(dist, 'index.html'))) fail('dist/index.html missing')
if (!fs.existsSync(infoPath)) fail('build-info.json missing')
const info = JSON.parse(fs.readFileSync(infoPath, 'utf8'))
if (info.buildTarget !== 'business-dashboard') fail(`unexpected buildTarget=${info.buildTarget}`)

const textFiles = filesBelow(dist).filter((file) => /\.(?:js|html|json|css)$/i.test(file))
const bundle = textFiles.map((file) => fs.readFileSync(file, 'utf8')).join('\n')
if (!bundle.includes('business-dashboard')) fail('AssistantClient business role marker missing')
if (!bundle.includes('client.hello') || !bundle.includes('action.catalog')) fail('AssistantClient protocol markers missing')
for (const action of requiredActions) {
  if (!bundle.includes(action)) fail(`formal action missing: ${action}`)
}
if (/simulateGesturePointer|simulateSpeech/.test(bundle)) fail('simulation control entered production bundle')
if (/wss?:\/\/[^\s"']*:8780(?:\/|[?"']|$)/i.test(bundle)) fail('production bundle contains a 8780 endpoint')
if (/localhost(?::80)?\/lintao\/tileset|localhost:8081\/jiankon\.mp4/i.test(bundle)) {
  fail('production bundle contains a legacy local static-resource endpoint')
}
if (/VUE_APP_(?:KDXF|XFYUN|OPENAI|DEEPSEEK|LLM|TTS|ASR)_[A-Z0-9_]*(?:KEY|SECRET|PASSWORD|APPID)/.test(bundle)) {
  fail('upstream provider credential identifier entered browser bundle')
}
if (/VUE_APP_(?:KDXF|XFYUN|OPENAI|DEEPSEEK)_[A-Z0-9_]*API_URL/.test(bundle)
  || /VUE_APP_(?:LLM|TTS|ASR)_API_URL/.test(bundle)) {
  fail('direct upstream provider URL entered browser bundle')
}
process.stdout.write(`business-dist verified: ${info.commit} dirty=${info.dirty}\n`)
