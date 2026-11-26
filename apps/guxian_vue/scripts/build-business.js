const path = require('path')
const fs = require('fs')
const { spawnSync } = require('child_process')

const root = path.resolve(__dirname, '..')
const cli = require.resolve('@vue/cli-service/bin/vue-cli-service')
const buildInfo = path.join(root, 'dist', 'build-info.json')
const bundledModel = path.join(root, 'public', 'lintao', 'tileset', '古贤水利枢纽.glb')
const configuredModelUrl = (process.env.VUE_APP_GUXIAN_MODEL_URL || '').trim()
if (/^(?:https?:\/\/)?(?:localhost|127\.0\.0\.1)(?::|\/|$)/i.test(configuredModelUrl)) {
  process.stderr.write('business build refused a loopback VUE_APP_GUXIAN_MODEL_URL\n')
  process.exit(1)
}
const providerCredentialNames = [
  'VUE_APP_KDXF_API_KEY', 'VUE_APP_KDXF_API_SECRET', 'VUE_APP_XFYUN_API_KEY',
  'VUE_APP_XFYUN_API_SECRET', 'VUE_APP_OPENAI_API_KEY', 'VUE_APP_DEEPSEEK_API_KEY',
  'VUE_APP_LLM_API_KEY', 'VUE_APP_TTS_API_KEY', 'VUE_APP_ASR_API_KEY',
  'VUE_APP_KDXF_APPID', 'VUE_APP_XFYUN_APPID',
]
const forbiddenBrowserSecretNames = [...providerCredentialNames, 'VUE_APP_ASSISTANT_TOKEN']

function run(command, args, env) {
  const result = spawnSync(command, args, { cwd: root, env, stdio: 'inherit' })
  if (result.error) throw result.error
  if (result.status !== 0) process.exit(result.status || 1)
}

const env = {
  ...process.env,
  NODE_ENV: 'production',
  BUILD_TARGET: 'business-dashboard',
  RUNTIME_MODE: process.env.RUNTIME_MODE || 'competition',
  VUE_APP_ASSISTANT_WS_URL: '',
  VUE_APP_ASSISTANT_TOKEN: '',
  VUE_APP_ASSISTANT_MANUAL_OVERRIDE_ENABLED: 'false',
  VUE_APP_GUXIAN_MODEL_URL: configuredModelUrl || (fs.existsSync(bundledModel)
    ? '/guxian/lintao/tileset/古贤水利枢纽.glb'
    : ''),
}
for (const name of providerCredentialNames) env[name] = ''

run(process.execPath, [cli, 'build'], env)
run(process.execPath, [path.join(__dirname, 'generate-build-info.js'), buildInfo], env)
run(process.execPath, [path.join(__dirname, 'verify-business-dist.js')], env)

const localEnvPath = path.join(root, '.env.local')
if (fs.existsSync(localEnvPath)) {
  const configured = new Map(fs.readFileSync(localEnvPath, 'utf8').split(/\r?\n/).flatMap((line) => {
    const match = line.match(/^\s*([A-Z0-9_]+)\s*=\s*(.*?)\s*$/)
    return match ? [[match[1], match[2].replace(/^['"]|['"]$/g, '')]] : []
  }))
  const dynamicForbiddenNames = [...configured.keys()].filter((name) => (
    /^VUE_APP_(?:KDXF|XFYUN|OPENAI|DEEPSEEK)_[A-Z0-9_]*(?:KEY|SECRET|TOKEN|PASSWORD|APPID|API_URL)$/.test(name)
    || /^VUE_APP_(?:LLM|TTS|ASR)_API_(?:KEY|SECRET|TOKEN|PASSWORD|URL)$/.test(name)
  ))
  const forbiddenValues = [...new Set([...forbiddenBrowserSecretNames, ...dynamicForbiddenNames])]
    .map((name) => configured.get(name) || '')
    .filter((value) => value.length >= 8)
  const bundle = fs.readdirSync(path.join(root, 'dist', 'js'))
    .filter((name) => name.endsWith('.js'))
    .map((name) => fs.readFileSync(path.join(root, 'dist', 'js', name), 'utf8'))
    .join('\n')
  if (forbiddenValues.some((value) => bundle.includes(value))) {
    process.stderr.write('business-dist verification failed: a local provider/device secret entered the browser bundle\n')
    process.exit(1)
  }
}
