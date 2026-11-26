import { spawn } from 'node:child_process'
import { existsSync, mkdirSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const repoRoot = path.resolve(__dirname, '..', '..')
const vueRoot = path.resolve(__dirname, '..')
const hydroModelsRoot = path.join(vueRoot, 'HydroModels')
const gatewayRoot = path.join(hydroModelsRoot, 'UnifiedGateway')
const huadongRoot = path.join(hydroModelsRoot, 'HuadongCode')
const defaultPort = Number(process.env.HYDRO_SMOKE_PORT || 8010)
const baseUrl = (process.env.VUE_APP_HYDRO_API_URL || `http://127.0.0.1:${defaultPort}`).replace(/\/$/, '')
const useExternalGateway = process.env.HYDRO_SMOKE_EXTERNAL === '1'
const outputRoot = path.join(gatewayRoot, '.pytest-tmp', 'frontend-huadong-smoke')
const datasetPath = process.env.VUE_APP_HUADONG_DATASET_PATH
  || path.join(huadongRoot, 'data', 'basin_001_hourly.csv')

let gatewayProcess = null

async function main() {
  mkdirSync(outputRoot, { recursive: true })
  if (!useExternalGateway) {
    gatewayProcess = startGateway(defaultPort)
    await waitForJson(`${baseUrl}/health`, 60_000)
  }

  const health = await postOrGet(`${baseUrl}/health`)
  assertEqual(health.service, 'unified-rest', 'UnifiedGateway health service')

  const huadongHealth = await postOrGet(`${baseUrl}/huadong/health`)
  assertEqual(huadongHealth.service, 'huadong-rest', 'Huadong health service')

  const tankenHealth = await postOrGet(`${baseUrl}/tanken/health`)
  assertEqual(tankenHealth.service, 'tanken-rest', 'Tanken health service')

  const forecast = await postJson(`${baseUrl}/huadong/forecast`, {
    dataset_path: datasetPath,
    output_root: path.join(outputRoot, 'forecast'),
  })
  const forecastCsv = requireArtifact(forecast, 'forecast')

  const analysis = await postJson(`${baseUrl}/huadong/analysis`, {
    dataset_path: datasetPath,
    output_root: path.join(outputRoot, 'analysis'),
    options: { column: 'streamflow' },
  })
  requireArtifact(analysis, 'analysis')

  const ensemble = await postJson(`${baseUrl}/huadong/ensemble`, {
    file_path: forecastCsv,
    output_root: path.join(outputRoot, 'ensemble'),
    options: {
      method: 'bma',
      observation_dataset: datasetPath,
      observation_column: 'streamflow',
    },
  })
  const ensembleCsv = requireArtifact(ensemble, 'ensemble')

  const correction = await postJson(`${baseUrl}/huadong/correction`, {
    file_path: ensembleCsv,
    output_root: path.join(outputRoot, 'correction'),
    options: {
      observation_dataset: datasetPath,
      observation_column: 'streamflow',
    },
  })
  const correctedCsv = requireArtifact(correction, 'correction')

  const risk = await postJson(`${baseUrl}/huadong/risk`, {
    file_path: correctedCsv,
    output_root: path.join(outputRoot, 'risk'),
    options: {
      thresholds: { flood: 300, severe: 500 },
      model_columns: ['corrected_forecast'],
    },
  })
  requireArtifact(risk, 'risk')

  const warning = await postJson(`${baseUrl}/huadong/warning`, {
    file_path: correctedCsv,
    output_root: path.join(outputRoot, 'warning'),
    options: {
      forecast_column: 'corrected_forecast',
      warning_threshold: 300,
      lead_time_hours: 24,
    },
  })
  requireArtifact(warning, 'warning')

  const tankenCases = await postOrGet(`${baseUrl}/tanken/cases`)
  if (!Array.isArray(tankenCases.cases) || tankenCases.cases.length === 0) {
    throw new Error('Tanken cases endpoint returned no cases')
  }

  console.log(JSON.stringify({
    status: 'ok',
    baseUrl,
    source: 'api',
    huadong: {
      forecast: forecastCsv,
      ensemble: ensembleCsv,
      correction: correctedCsv,
      warning: warning.small_summary || warning.summary || 'warning completed',
    },
    tanken: {
      count: tankenCases.count || tankenCases.cases.length,
    },
  }, null, 2))
}

function startGateway(port) {
  const pythonExe = localPython(gatewayRoot)
  const child = spawn(
    pythonExe,
    ['-m', 'uvicorn', 'gateway.app:create_app', '--factory', '--host', '127.0.0.1', '--port', String(port)],
    {
      cwd: gatewayRoot,
      env: { ...process.env, PYTHONPATH: gatewayRoot },
      stdio: ['ignore', 'pipe', 'pipe'],
      windowsHide: true,
    },
  )
  child.stdout.on('data', chunk => process.stdout.write(`[gateway] ${chunk}`))
  child.stderr.on('data', chunk => process.stderr.write(`[gateway] ${chunk}`))
  child.on('exit', code => {
    if (code !== null && code !== 0) {
      console.error(`[gateway] exited with code ${code}`)
    }
  })
  return child
}

function localPython(projectRoot) {
  const windowsPython = path.join(projectRoot, '.venv', 'Scripts', 'python.exe')
  if (existsSync(windowsPython)) return windowsPython
  const posixPython = path.join(projectRoot, '.venv', 'bin', 'python')
  if (existsSync(posixPython)) return posixPython
  return process.env.PYTHON || 'python'
}

async function waitForJson(url, timeoutMs) {
  const deadline = Date.now() + timeoutMs
  let lastError = null
  while (Date.now() < deadline) {
    try {
      return await postOrGet(url)
    } catch (error) {
      lastError = error
      await sleep(500)
    }
  }
  throw new Error(`Timed out waiting for ${url}: ${lastError?.message || 'unknown error'}`)
}

async function postOrGet(url) {
  const response = await fetch(url)
  if (!response.ok) {
    throw new Error(`${url} responded ${response.status}: ${await response.text()}`)
  }
  return response.json()
}

async function postJson(url, payload) {
  const response = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  if (!response.ok) {
    throw new Error(`${url} responded ${response.status}: ${await response.text()}`)
  }
  return response.json()
}

function requireArtifact(payload, key) {
  if (payload.status !== 'completed') {
    throw new Error(`${key} operation did not complete: ${JSON.stringify(payload)}`)
  }
  const artifactPath = payload.artifact_paths && payload.artifact_paths[key]
  if (!artifactPath || !existsSync(artifactPath)) {
    throw new Error(`${key} artifact missing: ${artifactPath || '<empty>'}`)
  }
  return artifactPath
}

function assertEqual(actual, expected, label) {
  if (actual !== expected) {
    throw new Error(`${label}: expected ${expected}, got ${actual}`)
  }
}

function sleep(ms) {
  return new Promise(resolve => setTimeout(resolve, ms))
}

try {
  await main()
} finally {
  if (gatewayProcess) {
    gatewayProcess.kill()
  }
}
