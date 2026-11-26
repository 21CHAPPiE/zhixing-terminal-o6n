<template>
  <section class="wifi-panel">
    <header>
      <div><strong>Wi‑Fi 设置</strong><small>{{ currentLabel }}</small></div>
      <button type="button" :disabled="busy" @click="scan">刷新</button>
    </header>
    <p v-if="error" class="error">{{ error }}</p>
    <div class="networks">
      <button
        v-for="network in networks"
        :key="network.ssid"
        type="button"
        class="network"
        @click="select(network)"
      >
        <span>{{ network.ssid }}</span><small>{{ network.signal }}% · {{ network.security || '开放网络' }}</small>
      </button>
      <p v-if="!networks.length && !busy">尚未扫描到可用网络</p>
    </div>
    <form v-if="selected" @submit.prevent="connect">
      <label>连接到 {{ selected.ssid }}</label>
      <input
        ref="password"
        v-model="password"
        type="password"
        autocomplete="new-password"
        placeholder="Wi‑Fi 密码（开放网络可留空）"
      >
      <div class="actions">
        <button type="button" @click="cancel">取消</button>
        <button type="submit" :disabled="busy">连接</button>
      </div>
    </form>
    <button v-if="connected" type="button" class="disconnect" :disabled="busy" @click="disconnect">
      断开当前网络
    </button>
  </section>
</template>

<script>
export default {
  name: 'WifiSettingsPanel',
  props: {
    service: { type: Object, required: true },
    networkStatus: { type: Object, default: () => ({}) },
  },
  data() {
    return { networks: [], selected: null, password: '', busy: false, error: '' }
  },
  computed: {
    connected() { return Boolean(this.networkStatus.connected || this.networkStatus.ssid) },
    currentLabel() {
      return this.connected
        ? `${this.networkStatus.ssid || '已连接'} · ${this.networkStatus.ip || this.networkStatus.currentIp || (this.networkStatus.ip_addresses || [])[0] || 'IP 获取中'}`
        : '当前未连接'
    },
  },
  mounted() { this.scan() },
  beforeDestroy() { this.password = '' },
  methods: {
    async scan() {
      this.busy = true
      this.error = ''
      try {
        const result = await this.service.scanWifi()
        const items = Array.isArray(result) ? result : (result.networks || result.items || [])
        this.networks = items
          .filter(item => item && item.ssid)
          .map(item => ({
            ssid: String(item.ssid),
            signal: Number(item.signal ?? item.signalStrength ?? 0),
            security: item.security || item.securityType || '',
          }))
      } catch (error) {
        this.error = error.message || 'Wi‑Fi 扫描失败'
      } finally {
        this.busy = false
      }
    },
    select(network) {
      this.password = ''
      this.selected = network
      this.$nextTick(() => this.$refs.password && this.$refs.password.focus())
    },
    cancel() { this.password = ''; this.selected = null },
    async connect() {
      if (!this.selected || this.busy) return
      this.busy = true
      this.error = ''
      const password = this.password
      try {
        await this.service.connectWifi(this.selected.ssid, password)
        this.cancel()
        await this.service.pollOnce()
      } catch (error) {
        this.error = error.message || 'Wi‑Fi 连接失败'
      } finally {
        this.password = ''
        this.busy = false
      }
    },
    async disconnect() {
      this.busy = true
      try {
        await this.service.disconnectWifi()
        await this.service.pollOnce()
      } catch (error) {
        this.error = error.message || '断开 Wi‑Fi 失败'
      } finally {
        this.busy = false
      }
    },
  },
}
</script>

<style scoped>
.wifi-panel { padding: 14px; border-top: 1px solid rgba(255,255,255,.08); }
header { display:flex; justify-content:space-between; align-items:center; gap:12px; }
header div { display:flex; flex-direction:column; gap:3px; } small { color:rgba(230,251,255,.55); }
button,input { border:1px solid rgba(103,232,249,.25); border-radius:8px; color:#e6fbff; background:rgba(8,34,45,.88); padding:9px 11px; }
.networks { display:grid; gap:6px; max-height:220px; margin:12px 0; overflow:auto; }
.network { display:flex; justify-content:space-between; text-align:left; }
form { display:grid; gap:8px; padding:12px; border-radius:10px; background:rgba(255,255,255,.04); }
.actions { display:flex; justify-content:flex-end; gap:8px; }.error{color:#fca5a5}.disconnect{width:100%;margin-top:8px}
/* O6N touch screen: >= 18px text, >= 20px / 48px buttons, taller scrollable list. */
.wifi-panel { font-size:18px; } header strong { font-size:22px; } small { font-size:16px; }
button,input { min-height:52px; padding:10px 16px; font-size:20px; }
.networks { gap:8px; max-height:min(46vh, 480px); }
.network small { align-self:center; }
</style>
