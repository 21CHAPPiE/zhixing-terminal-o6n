const fs = require('fs')
const path = require('path')
const { execFileSync } = require('child_process')

const frontendRoot = path.resolve(__dirname, '..')
const repositoryRoot = path.resolve(frontendRoot, '..', '..')
const outputPath = path.resolve(process.argv[2] || path.join(frontendRoot, 'dist', 'build-info.json'))

function readVersion() {
  return fs.readFileSync(path.join(repositoryRoot, 'VERSION'), 'utf8').trim()
}

function gitCommit() {
  return execFileSync('git', ['-C', repositoryRoot, 'rev-parse', 'HEAD'], { encoding: 'utf8' }).trim()
}

function gitBranch() {
  return execFileSync(
    'git',
    ['-C', repositoryRoot, 'rev-parse', '--abbrev-ref', 'HEAD'],
    { encoding: 'utf8' }
  ).trim()
}

function gitDirty() {
  return execFileSync(
    'git',
    ['-C', repositoryRoot, 'status', '--porcelain'],
    { encoding: 'utf8' }
  ).trim() !== ''
}

const appVersion = readVersion()
const commit = gitCommit()
const buildInfo = {
  appVersion,
  gitCommit: commit,
  gitBranch: gitBranch(),
  builtAt: new Date().toISOString(),
  buildTime: new Date().toISOString(),
  dirty: gitDirty(),
  buildTarget: process.env.BUILD_TARGET || 'business-dashboard',
  runtimeMode: process.env.RUNTIME_MODE || process.env.VUE_APP_RUNTIME_MODE || 'competition',
  buildMode: process.env.NODE_ENV || process.env.VUE_CLI_MODE || 'production',
  // Backward-compatible aliases for existing terminal widgets.
  version: appVersion,
  commit,
}

fs.mkdirSync(path.dirname(outputPath), { recursive: true })
const temporaryPath = `${outputPath}.tmp-${process.pid}`
fs.writeFileSync(temporaryPath, `${JSON.stringify(buildInfo, null, 2)}\n`, 'utf8')
fs.renameSync(temporaryPath, outputPath)
process.stdout.write(`build-info: ${outputPath} (${buildInfo.appVersion} ${buildInfo.gitCommit})\n`)
