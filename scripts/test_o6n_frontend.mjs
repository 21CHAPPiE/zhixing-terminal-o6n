// Supported device-free O6N suites. No live gateways or browser/device sessions.
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
const root = fileURLToPath(new URL('../', import.meta.url))
const files = ['packages/web-sdk/test/index.test.js',
  'apps/guxian_vue/tests/test_terminal_interaction.mjs',
  'apps/guxian_vue/tests/test_streaming_asr.mjs',
  'apps/guxian_vue/tests/test_cloud_asr_default.mjs',
  'apps/guxian_vue/tests/test_streaming_tts.mjs',
  'apps/guxian_vue/tests/test_competition_runtime.mjs']
for (const file of files) {
  const result = spawnSync(process.execPath, [file], { cwd: root, stdio: 'inherit', timeout: 30000 })
  if (result.error || result.status !== 0) process.exit(result.status || 1)
}
