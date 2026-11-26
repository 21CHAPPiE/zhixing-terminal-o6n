<template>
  <main class="startup-screen" role="status" aria-live="polite">
    <div class="startup-card">
      <div class="startup-mark">水</div>
      <h1>正在启动水利助手</h1>
      <p>{{ error || '正在等待本地后端服务就绪…' }}</p>
      <div class="service-list">
        <span :class="{ ok: backendReady }">后端服务</span>
        <span :class="{ ok: websocketReady }">WebSocket</span>
        <span :class="{ ok: gestureReady }">手势服务</span>
        <span :class="{ ok: networkReady }">网络服务</span>
      </div>
      <small>前端 {{ version }}</small>
    </div>
  </main>
</template>

<script>
export default {
  name: 'StartupWaiting',
  props: {
    snapshot: { type: Object, default: () => ({}) },
    terminalStatus: { type: Object, default: () => ({}) },
    buildInfo: { type: Object, default: () => ({}) },
  },
  computed: {
    backendReady() { return Boolean(this.snapshot.backend && this.snapshot.backend.ok) },
    websocketReady() { return this.terminalStatus.control === 'connected' },
    gestureReady() {
      const status = this.terminalStatus.terminalStatus || {}
      return Boolean(status.gesture && status.gesture.running)
    },
    networkReady() {
      const network = this.snapshot.network || {}
      return Boolean(
        network.connected
        || network.ip
        || network.currentIp
        || (Array.isArray(network.ip_addresses) && network.ip_addresses.length)
      )
    },
    error() {
      const value = this.snapshot.backend && this.snapshot.backend.error
      return value ? `后端暂不可用：${value}，正在自动重试` : ''
    },
    version() { return this.buildInfo.appVersion || this.buildInfo.version || 'unknown' },
  },
}
</script>

<style scoped>
.startup-screen { position: fixed; inset: 0; z-index: 30000; display: grid; place-items: center; color: #e6fbff; background: radial-gradient(circle at 50% 40%, #123b4a, #050d16 68%); }
.startup-card { width: min(560px, calc(100vw - 40px)); padding: 42px; text-align: center; border: 1px solid rgba(103,232,249,.25); border-radius: 24px; background: rgba(3,18,28,.86); box-shadow: 0 30px 80px rgba(0,0,0,.45); }
.startup-mark { width: 70px; height: 70px; margin: auto; display: grid; place-items: center; border-radius: 50%; color: #07141d; background: #67e8f9; font-size: 30px; font-weight: 700; animation: pulse 1.8s infinite; }
h1 { margin: 24px 0 10px; font-size: 28px; } p { color: rgba(230,251,255,.65); }
.service-list { display: grid; grid-template-columns: repeat(4,1fr); gap: 8px; margin: 28px 0; }
.service-list span { padding: 10px 5px; border-radius: 9px; color: #fca5a5; background: rgba(248,113,113,.08); font-size: 12px; }
.service-list span.ok { color: #86efac; background: rgba(74,222,128,.1); }
small { color: rgba(230,251,255,.46); }
@keyframes pulse { 50% { transform: scale(1.05); box-shadow: 0 0 35px rgba(103,232,249,.45); } }
@media(max-width:600px){.service-list{grid-template-columns:repeat(2,1fr)}.startup-card{padding:28px 20px}}
</style>
