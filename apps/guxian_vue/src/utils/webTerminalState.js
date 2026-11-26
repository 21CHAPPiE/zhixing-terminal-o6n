export function normaliseBuildInfo(value = {}) {
  return {
    appVersion: value.appVersion || value.version || 'unknown',
    gitCommit: value.gitCommit || value.commit || 'unknown',
    gitBranch: value.gitBranch || value.branch || 'unknown',
    builtAt: value.builtAt || '',
    buildMode: value.buildMode || value.mode || 'unknown',
  }
}

export function normaliseBackendVersion(value = {}) {
  return {
    appVersion: value.appVersion || value.app_version || value.backendVersion || value.version || 'unknown',
    gitCommit: value.gitCommit || value.git_commit || value.commit || 'unknown',
    repositoryPath: value.repositoryPath || value.repository_path || 'unavailable',
    pythonExecutable: value.pythonExecutable || value.python_executable || 'unavailable',
    runtimeMode: value.runtimeMode || value.runtime_mode || value.run_mode || value.mode || 'unknown',
    websocketPort: value.websocketPort || value.websocket_port || 'unavailable',
    competitionRuntimeEnabled: Boolean(
      value.competitionRuntimeEnabled ?? value.competition_runtime_enabled
    ),
  }
}

export function isCoreHealthReady(health = {}) {
  return health.core_ready === true && health.runtime_ready === true
    && health.control_ws === true && health.audio_ws === true
    && health.status === 'ready'
}

export function compareBuilds(frontend, backend) {
  const front = normaliseBuildInfo(frontend)
  const back = normaliseBackendVersion(backend)
  if (front.gitCommit === 'unknown' || back.gitCommit === 'unknown') return 'unknown'
  if (front.gitCommit === back.gitCommit) return 'match'
  // dist-terminal/build-info.json 记录的是"构建那一刻"的 HEAD，而构建产物随后又要被提交
  // 进仓库一次——这意味着提交后 HEAD 必然比 build-info 里的 commit 新一位，是这套
  // "构建产物与源码同仓库提交"部署流程的正常噪音，不代表真的前后端版本不同步。
  // appVersion 才是这里真正有意义的发布单元，一致就不当作 mismatch 处理。
  if (front.appVersion !== 'unknown' && front.appVersion === back.appVersion) return 'match'
  return 'mismatch'
}

export function createTerminalSnapshot() {
  return {
    phase: 'starting',
    backend: { ok: false, error: null },
    health: null,
    system: null,
    version: null,
    network: null,
    lastUpdatedAt: 0,
    consecutiveFailures: 0,
  }
}

export function reduceTerminalSnapshot(previous, result, now = Date.now()) {
  const next = { ...previous, lastUpdatedAt: now }
  if (result.ok) {
    next.phase = 'ready'
    next.backend = { ok: true, error: null }
    next.health = result.health ?? previous.health
    next.system = result.system ?? previous.system
    next.version = result.version ?? previous.version
    next.network = result.network ?? previous.network
    next.consecutiveFailures = 0
    return next
  }
  next.phase = previous.phase === 'ready' || previous.phase === 'reconnecting'
    ? 'reconnecting'
    : 'starting'
  next.backend = { ok: false, error: result.error || 'backend_unavailable' }
  next.health = result.health ?? previous.health
  next.consecutiveFailures = Math.min(99, (previous.consecutiveFailures || 0) + 1)
  return next
}
