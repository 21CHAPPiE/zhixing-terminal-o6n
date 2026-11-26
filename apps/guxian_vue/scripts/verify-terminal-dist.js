// Checks the built terminal, not a mock DOM or a business dashboard bundle.
const fs = require('fs')
const path = require('path')
const { execFileSync } = require('child_process')
const root = path.resolve(__dirname, '../../..')
const dist = path.resolve(process.argv[2] || path.join(__dirname, '../dist-terminal'))
function assert(condition, message) { if (!condition) throw new Error(message) }
function files(directory) {
  return fs.readdirSync(directory, { withFileTypes: true }).flatMap(entry => {
    const name = path.join(directory, entry.name)
    return entry.isDirectory() ? files(name) : [name]
  })
}
assert(fs.existsSync(path.join(dist, 'index.html')), 'terminal index is missing')
const info = JSON.parse(fs.readFileSync(path.join(dist, 'build-info.json'), 'utf8'))
const commit = execFileSync('git', ['rev-parse', 'HEAD'], { cwd: root, encoding: 'utf8' }).trim()
assert(info.buildTarget === 'rock5a-local-terminal', 'wrong build target')
assert(info.gitCommit === commit && info.commit === commit, 'build does not match current commit')
const bundle = files(dist).filter(file => /\.(js|json|css|html)$/.test(file))
  .map(file => fs.readFileSync(file, 'utf8')).join('\n')
for (const marker of ['local_terminal', 'speech.transcript', 'action.result', 'task.undo']) {
  assert(bundle.includes(marker), `missing terminal protocol: ${marker}`)
}
assert(!bundle.includes('O6N_TEST_CANARY_'), 'test credential canary leaked into terminal bundle')
assert(!/\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b/.test(bundle), 'credential-shaped JWT leaked into terminal bundle')
assert(!/wss?:\/\/[^\s"']*:8780(?:\/|[?"']|$)/i.test(bundle), 'demo server endpoint entered terminal bundle')
console.log(`terminal-dist verified: ${commit}; credential canaries absent`)
