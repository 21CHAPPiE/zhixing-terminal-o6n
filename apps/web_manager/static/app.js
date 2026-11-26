const WS_SCHEME = location.protocol === 'https:' ? 'wss' : 'ws'
const WS_URL = `${WS_SCHEME}://${location.host}/ws/control`

let ws = null
let reconnectTimer = null
let reconnectAttempt = 0
let heartbeatTimer = null

function connectWS() {
  clearTimeout(reconnectTimer)
  stopHeartbeat()
  setConnectionState('connecting')

  try {
    ws = new WebSocket(WS_URL)
  } catch (error) {
    scheduleReconnect(error.message)
    return
  }

  ws.onopen = () => {
    reconnectAttempt = 0
    setConnectionState('connected')
    appendLog('info', '控制 WebSocket 已连接')
    sendPing()
    heartbeatTimer = setInterval(sendPing, 5000)
  }

  ws.onmessage = event => {
    if (typeof event.data !== 'string') return
    try {
      handleMessage(JSON.parse(event.data))
    } catch (error) {
      appendLog('warn', `收到无法解析的消息：${error.message}`)
    }
  }

  ws.onerror = () => setConnectionState('error')
  ws.onclose = event => {
    stopHeartbeat()
    setConnectionState('disconnected')
    scheduleReconnect(event.reason || `close ${event.code}`)
  }
}

function scheduleReconnect(reason) {
  reconnectAttempt += 1
  const delay = Math.min(1000 * (2 ** Math.min(reconnectAttempt - 1, 5)), 30000)
  appendLog('warn', `链路断开（${reason || '未知原因'}），${Math.round(delay / 1000)} 秒后重连`)
  reconnectTimer = setTimeout(connectWS, delay)
}

function stopHeartbeat() {
  if (heartbeatTimer) clearInterval(heartbeatTimer)
  heartbeatTimer = null
}

function sendPing() {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: 'ping', timestamp: Date.now() }))
  }
}

function handleMessage(message) {
  if (message.type === 'connected') {
    setText('terminal-name', message.device_id || message.model || 'Rock5A')
    setText('version-tag', `协议 v${message.protocol_version || '2.0'}`)
    appendLog('info', `终端握手成功：${message.device_id || 'Rock5A'}`)
    return
  }
  if (message.type !== 'data') return
  if (message.topic === 'device/rock5a/status') updateTerminalStatus(message.payload || {})
  if (message.topic === 'device/rock5a/gesture') updateGesture(message.payload || {})
}

function updateTerminalStatus(status) {
  setText('terminal-name', status.device_id || 'Rock5A')
  setText('metric-mode', status.mode || '--')
  setText('metric-fps', `${numberOrDash((status.gesture || {}).fps, 1)} FPS`)
  setText('metric-cpu', `${numberOrDash(status.cpu_percent, 0)}%`)
  setText('metric-memory', `${numberOrDash(status.memory_percent, 0)}%`)
  setText('metric-npu', `${npuPeak(status.npu_percent)}%`)
  setText('metric-uptime', formatUptime(status.uptime_s))
  setText('metric-control-clients', String((status.control_ws || {}).current_clients || 0))
  setText('metric-audio-clients', String((status.audio_ws || {}).clients || 0))

  setCapability('cap-control', 'control-state', Boolean((status.control_ws || {}).running), '服务在线', '服务离线')
  setCapability('cap-gesture', 'gesture-state', Boolean((status.gesture || {}).running),
    (status.gesture || {}).control_enabled ? '识别中 · 控制已激活' : '识别中 · 等待激活', '识别流停止')
  setCapability('cap-audio', 'audio-state', Boolean((status.audio_capture || {}).running && (status.audio_ws || {}).running),
    (status.audio_ws || {}).clients ? '语音通道工作中' : '采集就绪 · 按需连接', '音频链路未就绪')
  setCapability('cap-camera', 'camera-state', Boolean((status.camera || {}).running),
    `相机 #${(status.camera || {}).camera_id ?? 0} 在线`, '相机未就绪')

  const enabled = Boolean((status.gesture || {}).control_enabled)
  const pill = document.getElementById('gesture-enabled')
  pill.textContent = enabled ? '控制已激活' : '待激活'
  pill.classList.toggle('ok', enabled)
}

function updateGesture(payload) {
  const handName = payload.primary_hand === 'left' ? '左手' : '右手'
  const hand = payload.primary_hand === 'left' ? payload.left : payload.right
  const fallback = payload.gesture ? payload : null
  const gesture = (hand || fallback || {}).gesture || '无'
  setText('last-gesture', gesture)
  setText('gesture-hand', `主手：${handName}`)
}

async function checkHealth() {
  try {
    const response = await fetch('/api/terminal/health', { cache: 'no-store' })
    const health = await response.json()
    const controlOk = health.control_ws === true || Boolean(health.control && health.control.ok)
    const audioOk = health.audio_ws === true || Boolean(health.audio && health.audio.ok)
    appendLog(response.ok ? 'info' : 'warn',
      `服务检查：控制 ${controlOk ? '正常' : '异常'}，音频 ${audioOk ? '正常' : '异常'}`)
  } catch (error) {
    appendLog('error', `服务检查失败：${error.message}`)
  }
}

function setCapability(cardId, textId, healthy, goodText, badText) {
  document.getElementById(cardId).classList.toggle('healthy', healthy)
  setText(textId, healthy ? goodText : badText)
}

function setConnectionState(state) {
  const labels = {
    connected: '控制链路已连接',
    connecting: '正在连接控制链路…',
    disconnected: '控制链路已断开',
    error: '控制链路连接错误',
  }
  const dot = document.getElementById('ws-dot')
  dot.className = `status-dot ${state}`
  setText('ws-status-text', labels[state] || labels.disconnected)
  setCapability('cap-control', 'control-state', state === 'connected', labels[state], labels[state])
}

function appendLog(level, message) {
  const container = document.getElementById('log-container')
  const line = document.createElement('div')
  line.className = `log-line log-${level}`
  line.textContent = `[${new Date().toLocaleTimeString('zh-CN', { hour12: false })}] ${message}`
  container.prepend(line)
  while (container.children.length > 80) container.lastChild.remove()
}

function setText(id, value) {
  const element = document.getElementById(id)
  if (element) element.textContent = value
}

function numberOrDash(value, digits) {
  const number = Number(value)
  return Number.isFinite(number) ? number.toFixed(digits) : '--'
}

function npuPeak(values) {
  const numbers = Array.isArray(values) ? values.map(Number).filter(Number.isFinite) : []
  return numbers.length ? Math.max(...numbers).toFixed(0) : '--'
}

function formatUptime(value) {
  const seconds = Number(value)
  if (!Number.isFinite(seconds)) return '--'
  const hours = Math.floor(seconds / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  return hours ? `${hours} 小时 ${minutes} 分` : `${minutes} 分钟`
}

document.addEventListener('DOMContentLoaded', () => {
  document.getElementById('btn-reconnect').addEventListener('click', connectWS)
  document.getElementById('btn-health').addEventListener('click', checkHealth)
  document.getElementById('btn-clear-logs').addEventListener('click', () => {
    document.getElementById('log-container').innerHTML = ''
  })
  connectWS()
  checkHealth()
})
