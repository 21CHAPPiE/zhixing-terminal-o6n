<template>
  <div class="terminal-shell">
    <StartupWaiting
      v-if="!hadReady"
      :snapshot="snapshot"
      :terminal-status="effectiveTerminalStatus"
      :build-info="buildInfo"
    />
    <div v-show="hadReady" class="terminal-main"><slot /></div>
    <div v-if="hadReady && !backendReady" class="connection-banner" role="alert">
      后端连接已断开，正在自动重连；当前界面保留最后有效状态
    </div>
    <div v-else-if="versionMismatch" class="version-banner" role="alert">
      前后端 Git commit 不一致，请重新部署匹配版本
    </div>
    <div v-if="globalError" class="error-banner" role="alert">{{ globalError }}</div>
    <DeviceStatusDrawer
      ref="drawer"
      :open="drawerOpen"
      :snapshot="snapshot"
      :terminal-status="effectiveTerminalStatus"
      :build-info="buildInfo"
      :service="service"
      @toggle="drawerOpen = !drawerOpen"
    />
    <DiagnosticsPanel
      v-if="diagnosticsOpen"
      :snapshot="snapshot"
      :terminal-status="effectiveTerminalStatus"
      :build-info="buildInfo"
      @close="diagnosticsOpen = false"
    />
    <WebVirtualKeyboard ref="keyboard" :enabled="keyboardEnabled" @submit="$emit('keyboard-submit', $event)" />
  </div>
</template>

<script>
import DeviceStatusDrawer from './DeviceStatusDrawer.vue'
import DiagnosticsPanel from './DiagnosticsPanel.vue'
import StartupWaiting from './StartupWaiting.vue'
import WebVirtualKeyboard from './WebVirtualKeyboard.vue'
import { WebTerminalService } from '../../services/webTerminalService.js'
import { compareBuilds } from '../../utils/webTerminalState.js'

export default {
  name: 'Rock5aTerminalShell',
  components: { DeviceStatusDrawer, DiagnosticsPanel, StartupWaiting, WebVirtualKeyboard },
  props: {
    terminalStatus: { type: Object, default: () => ({}) },
    buildInfo: { type: Object, default: () => ({}) },
    deriveTerminalStatusFromHealth: { type: Boolean, default: false },
  },
  data() {
    const service = new WebTerminalService({
      baseUrl: process.env.VUE_APP_WEB_TERMINAL_API_URL || '',
    })
    return {
      service,
      snapshot: service.snapshot,
      hadReady: false,
      drawerOpen: false,
      diagnosticsOpen: false,
      globalError: '',
      keyboardFallback: process.env.VUE_APP_VIRTUAL_KEYBOARD_ENABLED !== 'false',
      unsubscribe: null,
    }
  },
  computed: {
    backendReady() { return Boolean(this.snapshot.backend && this.snapshot.backend.ok) },
    effectiveTerminalStatus() {
      const status = this.terminalStatus || {}
      if (!this.deriveTerminalStatusFromHealth) return status
      const health = this.snapshot.health || {}
      return {
        ...status,
        control: status.control || (health.control_ws ? 'connected' : 'offline'),
        audio: status.audio || (health.audio_ws ? 'connected' : 'offline'),
      }
    },
    keyboardEnabled() {
      const features = this.snapshot.health && this.snapshot.health.features
      return features && typeof features.virtual_keyboard === 'boolean'
        ? features.virtual_keyboard
        : this.keyboardFallback
    },
    versionMismatch() {
      return compareBuilds(this.buildInfo, this.snapshot.version || {}) === 'mismatch'
    },
  },
  mounted() {
    this.unsubscribe = this.service.subscribe(snapshot => {
      this.snapshot = snapshot
      if (snapshot.backend && snapshot.backend.ok) this.hadReady = true
    })
    this.service.start()
    window.addEventListener('keydown', this.onKeydown)
    window.addEventListener('error', this.onGlobalError)
    window.addEventListener('unhandledrejection', this.onUnhandledRejection)
  },
  beforeDestroy() {
    this.service.stop()
    if (this.unsubscribe) this.unsubscribe()
    window.removeEventListener('keydown', this.onKeydown)
    window.removeEventListener('error', this.onGlobalError)
    window.removeEventListener('unhandledrejection', this.onUnhandledRejection)
  },
  methods: {
    // Touch entry points used by the terminal home cards.
    openDrawer(tab) {
      this.drawerOpen = true
      if (tab && this.$refs.drawer) this.$refs.drawer.tab = tab
    },
    openKeyboard() {
      this.drawerOpen = false
      if (this.$refs.keyboard) this.$refs.keyboard.openStandalone()
    },
    onKeydown(event) {
      if (event.ctrlKey && event.shiftKey && String(event.key).toLowerCase() === 'd') {
        event.preventDefault()
        this.diagnosticsOpen = !this.diagnosticsOpen
      }
    },
    onGlobalError(event) {
      this.globalError = `页面错误：${event.message || '未知错误'}`
      window.setTimeout(() => { this.globalError = '' }, 8000)
    },
    onUnhandledRejection(event) {
      const reason = event.reason
      this.globalError = `请求失败：${(reason && reason.message) || '未知错误'}`
      window.setTimeout(() => { this.globalError = '' }, 8000)
    },
  },
}
</script>

<style scoped>
.terminal-shell,.terminal-main{width:100%;height:100%}
.connection-banner,.version-banner,.error-banner{position:fixed;left:50%;top:12px;z-index:27000;transform:translateX(-50%);padding:10px 18px;border-radius:9px;color:#fde68a;background:rgba(120,53,15,.94);box-shadow:0 8px 30px rgba(0,0,0,.35)}
.version-banner{background:rgba(127,29,29,.94);color:#fee2e2}
.error-banner{top:auto;bottom:14px;color:#fee2e2;background:rgba(127,29,29,.94)}
</style>
