const path = require('path')
const { spawnSync } = require('child_process')

const frontendRoot = path.resolve(__dirname, '..')
const cli = require.resolve('@vue/cli-service/bin/vue-cli-service')
const configPath = path.join(frontendRoot, 'vue.terminal.config.js')
const outputPath = path.join(frontendRoot, 'dist-terminal', 'build-info.json')

function runNode(script, args, env) {
  const result = spawnSync(process.execPath, [script, ...args], {
    cwd: frontendRoot,
    env,
    stdio: 'inherit',
  })
  if (result.error) throw result.error
  if (result.status !== 0) process.exit(result.status || 1)
}

const env = {
  ...process.env,
  NODE_ENV: 'production',
  VUE_APP_COMPETITION_RUNTIME_ENABLED: 'true',
  VUE_APP_ASSISTANT_CLIENT_ROLE: 'local_terminal',
  VUE_APP_ASSISTANT_CLIENT_ID: 'o6n-local-terminal',
  VUE_APP_ASSISTANT_TOKEN: '',
  VUE_APP_ASSISTANT_MANUAL_OVERRIDE_ENABLED: 'false',
  // Compile-time switch for the HydroPet digital human; without it the pet is not rendered.
  VUE_APP_HYDRO_PET_ENABLED: process.env.VUE_APP_HYDRO_PET_ENABLED || 'true',
  VUE_CLI_SERVICE_CONFIG_PATH: configPath,
  BUILD_TARGET: 'rock5a-local-terminal',
  RUNTIME_MODE: 'rock5a-terminal',
}

runNode(cli, ['build'], env)
runNode(path.join(__dirname, 'sanitize-terminal-dist.js'), [], env)
runNode(path.join(__dirname, 'generate-build-info.js'), [outputPath], env)

runNode(path.join(__dirname, 'verify-terminal-dist.js'), [path.join(frontendRoot, 'dist-terminal')], env)
