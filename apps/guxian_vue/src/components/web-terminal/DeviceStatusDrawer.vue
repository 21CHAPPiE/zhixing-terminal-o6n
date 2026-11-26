<template>
  <aside class="drawer" :class="{ open }">
    <button class="handle" type="button" :aria-expanded="String(open)" @click="$emit('toggle')">
      {{ open ? '关闭' : '设备' }}
    </button>
    <div v-if="open" class="content">
      <header><strong>O6N 设备状态</strong><span :class="{ ok: backendOk }">{{ backendOk ? '在线' : '重连中' }}</span></header>
      <dl>
        <div><dt>CPU</dt><dd>{{ metric('cpu', 'cpu_percent', '%') }}</dd></div>
        <div><dt>内存</dt><dd>{{ metric('memory', 'memory_used_mb', ' MB') }}</dd></div>
        <div><dt>温度</dt><dd>{{ metric('temperature', 'temperature_c', '℃') }}</dd></div>
        <div><dt>摄像头</dt><dd>{{ availability('camera') }}</dd></div>
        <div><dt>麦克风</dt><dd>{{ availability('microphone') }}</dd></div>
        <div><dt>手势</dt><dd>{{ websocketGesture }}</dd></div>
        <div><dt>WebSocket</dt><dd>{{ terminalStatus.control === 'connected' ? '已连接' : '离线' }}</dd></div>
        <div><dt>网络</dt><dd>{{ network.ssid || network.ip || (system.network && system.network.ip) || '未连接' }}</dd></div>
      </dl>
      <nav>
        <button type="button" :disabled="!wifiEnabled" :class="{ active: tab === 'wifi' }" @click="tab = 'wifi'">Wi‑Fi</button>
        <button type="button" :class="{ active: tab === 'gesture' }" @click="tab = 'gesture'">手势</button>
        <button type="button" :class="{ active: tab === 'about' }" @click="tab = 'about'">版本</button>
      </nav>
      <WifiSettingsPanel v-if="tab === 'wifi' && wifiEnabled" :service="service" :network-status="network" />
      <p v-else-if="tab === 'wifi'" class="feature-disabled">Wi‑Fi 管理已在运行时配置中关闭</p>
      <section v-else-if="tab === 'gesture'" class="gesture-debug">
        <div class="gesture-video">
          <img v-if="gestureStreamOn" :src="gestureStreamSrc" alt="手势识别画面" @error="onStreamError" />
          <p v-else class="gesture-hint">手势画面已暂停</p>
        </div>
        <dl class="gesture-state">
          <div><dt>左手</dt><dd>{{ gestureState.left_gesture || '无' }}</dd></div>
          <div><dt>右手</dt><dd>{{ gestureState.right_gesture || '无' }}</dd></div>
          <div><dt>双手联动</dt><dd>{{ combinedLabel }}</dd></div>
          <div><dt>置信度</dt><dd>{{ confidenceLabel }}</dd></div>
          <div><dt>控制</dt><dd>{{ gestureState.control_enabled ? '已启用' : '未启用' }}</dd></div>
          <div><dt>帧率</dt><dd>{{ gestureFps }}</dd></div>
        </dl>
      </section>
      <div v-else class="about">
        <p>前端：{{ front.appVersion }} · {{ short(front.gitCommit) }}</p>
        <p>后端：{{ back.appVersion }} · {{ short(back.gitCommit) }}</p>
        <p>模式：O6N 本地终端</p>
        <p class="path">仓库：{{ back.repositoryPath }}</p>
        <strong v-if="comparison === 'mismatch'" class="warning">前后端 Git commit 不一致</strong>
      </div>
    </div>
  </aside>
</template>

<script>
import WifiSettingsPanel from './WifiSettingsPanel.vue'
import { compareBuilds, normaliseBackendVersion, normaliseBuildInfo } from '../../utils/webTerminalState.js'

export default {
  name: 'DeviceStatusDrawer',
  components: { WifiSettingsPanel },
  props: {
    open: Boolean,
    snapshot: { type: Object, default: () => ({}) },
    terminalStatus: { type: Object, default: () => ({}) },
    buildInfo: { type: Object, default: () => ({}) },
    service: { type: Object, required: true },
  },
  data() {
    return {
      tab: 'about',
      gestureStreamOn: false,
      gestureStreamSrc: '',
      gestureState: {},
      _gestureTimer: null,
    }
  },
  computed: {
    backendOk() { return Boolean(this.snapshot.backend && this.snapshot.backend.ok) },
    system() { return this.snapshot.system || {} },
    network() { return this.snapshot.network || {} },
    front() { return normaliseBuildInfo(this.buildInfo) },
    back() { return normaliseBackendVersion(this.snapshot.version || {}) },
    comparison() { return compareBuilds(this.front, this.back) },
    wifiEnabled() {
      const features = this.snapshot.health && this.snapshot.health.features
      return !features || features.wifi_management !== false
    },
    websocketGesture() {
      const telemetry = this.terminalStatus.terminalStatus || {}
      if (telemetry.gesture && telemetry.gesture.running) return '运行中'
      // Fall back to /api/system/status gesture (populated from the runtime's
      // device/rock5a/status broadcast) when the WS telemetry channel isn't wired.
      return this.availability('gesture')
    },
    combinedLabel() {
      const c = this.gestureState.combined_gesture
      return !c || c === 'none' ? '无' : c
    },
    confidenceLabel() {
      const v = this.gestureState.confidence
      return typeof v === 'number' ? `${Math.round(v * 100)}%` : '—'
    },
    gestureFps() {
      const g = this.system.gesture
      const fps = g && typeof g === 'object' ? g.value : null
      return typeof fps === 'number' ? `${fps} fps` : '—'
    },
  },
  watch: {
    tab(next) {
      if (next === 'gesture') this.startGestureDebug()
      else this.stopGestureDebug()
    },
    open(isOpen) {
      // 抽屉关闭时务必停掉推流，释放运行时按需编码开销。
      if (!isOpen) this.stopGestureDebug()
      else if (this.tab === 'gesture') this.startGestureDebug()
    },
  },
  beforeDestroy() {
    this.stopGestureDebug()
  },
  methods: {
    metric(primary, legacy, suffix) {
      const metric = this.system[primary] ?? this.system[legacy]
      const value = metric && typeof metric === 'object' ? metric.value : metric
      if (value && typeof value === 'object') {
        if (primary.toLowerCase().includes('memory')) {
          const bytes = value.used_bytes
          return Number.isFinite(bytes) ? `${Math.round(bytes / 1048576)} MB` : '未就绪'
        }
      }
      return value === null || value === undefined ? '未就绪' : `${value}${suffix}`
    },
    availability(key) {
      const value = this.system[key]
      if (value === null || value === undefined) return '未就绪'
      if (typeof value === 'object') {
        if (!value.available) return '未就绪'
        return value.status || String(value.value ?? 'online')
      }
      return String(value)
    },
    short(value) {
      const text = String(value || 'unknown')
      return text === 'unknown' ? text : text.slice(0, 12)
    },
    startGestureDebug() {
      // cache-buster 确保每次打开都是新连接，避免复用已断开的 MJPEG 连接。
      this.gestureStreamSrc = `/api/gesture/stream?t=${Date.now()}`
      this.gestureStreamOn = true
      this.pollGestureState()
      if (!this._gestureTimer) {
        this._gestureTimer = window.setInterval(this.pollGestureState, 1000)
      }
    },
    stopGestureDebug() {
      this.gestureStreamOn = false
      this.gestureStreamSrc = ''
      if (this._gestureTimer) {
        window.clearInterval(this._gestureTimer)
        this._gestureTimer = null
      }
    },
    onStreamError() {
      // 流断开（运行时未提供画面）时不反复重连，仅提示暂停。
      this.gestureStreamOn = false
    },
    async pollGestureState() {
      try {
        const resp = await fetch(`/api/gesture/state?t=${Date.now()}`, { cache: 'no-store' })
        if (resp.ok) this.gestureState = await resp.json()
      } catch (error) {
        // 状态拉取失败保持上一次值，不打断画面。
      }
    },
  },
}
</script>

<style scoped>
.drawer { position:fixed; top:0; right:0; z-index:25000; height:100vh; pointer-events:none; }
.handle { position:absolute; top:92px; right:0; pointer-events:auto; padding:10px 12px; border:1px solid rgba(103,232,249,.3); border-radius:10px 0 0 10px; color:#cffafe; background:#092432; }
.drawer.open .handle { right:390px; }
.content { width:min(390px,calc(100vw - 46px)); height:100%; pointer-events:auto; overflow:auto; color:#e6fbff; background:rgba(3,17,27,.97); box-shadow:-20px 0 60px rgba(0,0,0,.4); }
header { display:flex; justify-content:space-between; padding:22px 18px 14px; } header span{color:#fca5a5}header span.ok{color:#86efac}
dl { display:grid; grid-template-columns:1fr 1fr; gap:7px; padding:0 14px; } dl div{padding:9px;border-radius:8px;background:rgba(255,255,255,.04)}dt{font-size:11px;color:rgba(230,251,255,.52)}dd{margin:4px 0 0}
nav{display:flex;gap:8px;padding:14px}button{border:1px solid rgba(103,232,249,.24);border-radius:8px;color:#cffafe;background:rgba(8,34,45,.9);padding:8px 12px}.active{background:#0e7490}
.about{padding:0 16px}.path{overflow-wrap:anywhere}.warning{display:block;padding:10px;border-radius:8px;color:#fde68a;background:rgba(245,158,11,.13)}
.feature-disabled{margin:14px;padding:12px;border-radius:8px;color:#fde68a;background:rgba(245,158,11,.12)}button:disabled{cursor:not-allowed;opacity:.45}
.gesture-debug{padding:0 14px 16px}
.gesture-video{width:100%;aspect-ratio:16/9;display:grid;place-items:center;border-radius:10px;overflow:hidden;background:#02080d;border:1px solid rgba(103,232,249,.16)}
.gesture-video img{width:100%;height:100%;object-fit:contain}
.gesture-hint{color:rgba(230,251,255,.5);font-size:13px}
.gesture-state{display:grid;grid-template-columns:1fr 1fr;gap:7px;margin-top:12px}
.gesture-state div{padding:9px;border-radius:8px;background:rgba(255,255,255,.04)}
.gesture-state dt{font-size:11px;color:rgba(230,251,255,.52)}
.gesture-state dd{margin:4px 0 0;font-size:14px}
/* O6N small touch screen: readable sizes (body >= 18px, buttons >= 20px / 48px targets, titles >= 22px). */
.drawer { font-size:18px; }
.handle { top:28px; min-height:56px; padding:12px 22px; white-space:nowrap; font-size:20px; border-radius:14px 0 0 14px; }
.drawer.open .handle { right:min(520px,calc(100vw - 46px)); }
.content { width:min(520px,calc(100vw - 46px)); }
header strong { font-size:24px; } header span { font-size:18px; }
dl div, .gesture-state div { padding:12px 14px; }
dt, .gesture-state dt { font-size:16px; } dd, .gesture-state dd { font-size:20px; overflow-wrap:anywhere; }
nav { flex-wrap:wrap; } button { min-height:48px; padding:10px 18px; font-size:20px; }
.about, .feature-disabled, .gesture-hint { font-size:18px; }
</style>
