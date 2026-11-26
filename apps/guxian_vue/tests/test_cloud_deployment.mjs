import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath, pathToFileURL } from 'node:url'

const here = path.dirname(fileURLToPath(import.meta.url))
const root = path.resolve(here, '..')

test('build-info loader rejects an HTML SPA fallback before JSON parsing', async () => {
  const moduleUrl = pathToFileURL(path.join(root, 'src', 'utils', 'buildInfo.js')).href
  const { fetchBuildInfo } = await import(moduleUrl)
  const response = {
    ok: true,
    status: 200,
    headers: { get: () => 'text/html; charset=utf-8' },
    text: async () => '<!DOCTYPE html><html></html>',
  }

  await assert.rejects(
    fetchBuildInfo('/guxian/', async () => response),
    /returned HTML/,
  )
})

test('build-info loader accepts a generated JSON document', async () => {
  const moduleUrl = pathToFileURL(path.join(root, 'src', 'utils', 'buildInfo.js')).href
  const { fetchBuildInfo } = await import(moduleUrl)
  const response = {
    ok: true,
    status: 200,
    headers: { get: () => 'application/json' },
    text: async () => JSON.stringify({ version: '1.2.3', commit: 'abc123' }),
  }

  assert.deepEqual(await fetchBuildInfo('/guxian/', async () => response), {
    version: '1.2.3',
    commit: 'abc123',
  })
})

test('cloud-facing source uses the deployment base for public media', () => {
  const bubble = fs.readFileSync(path.join(root, 'src', 'components', 'bubble.vue'), 'utf8')
  assert.match(bubble, /process\.env\.BASE_URL}jiankon\.mp4/)
  assert.doesNotMatch(bubble, /localhost:8081/)
})
