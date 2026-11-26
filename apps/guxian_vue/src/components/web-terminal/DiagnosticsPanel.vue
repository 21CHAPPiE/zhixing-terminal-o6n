<template>
  <div class="backdrop" @click.self="$emit('close')">
    <section role="dialog" aria-modal="true" aria-label="诊断信息">
      <header><strong>终端诊断</strong><button type="button" @click="$emit('close')">关闭</button></header>
      <div class="pet-toggle">
        <span>水利助手角色动画</span>
        <button type="button" @click="togglePet">{{ petEnabled ? '关闭' : '开启' }}</button>
      </div>
      <pre>{{ formatted }}</pre>
    </section>
  </div>
</template>
<script>
import { hydroPetToggleState, setHydroPetEnabled } from '../../services/hydroPetToggle.js'

export default {
  name: 'DiagnosticsPanel',
  props: {
    snapshot: { type: Object, default: () => ({}) },
    terminalStatus: { type: Object, default: () => ({}) },
    buildInfo: { type: Object, default: () => ({}) },
  },
  computed: {
    petEnabled() {
      return hydroPetToggleState.enabled
    },
    formatted() {
      return JSON.stringify({
        frontend: this.buildInfo,
        backend: this.snapshot.version,
        health: this.snapshot.backend,
        system: this.snapshot.system,
        network: this.snapshot.network,
        websocket: {
          control: this.terminalStatus.control,
          audio: this.terminalStatus.audio,
          reconnectAttempt: this.terminalStatus.reconnectAttempt,
          error: this.terminalStatus.error,
        },
      }, null, 2)
    },
  },
  methods: {
    togglePet() {
      setHydroPetEnabled(!this.petEnabled)
    },
  },
}
</script>
<style scoped>
.backdrop{position:fixed;inset:0;z-index:29000;display:grid;place-items:center;background:rgba(0,0,0,.62)}
section{width:min(760px,calc(100vw - 30px));max-height:80vh;overflow:auto;color:#dffbff;border:1px solid rgba(103,232,249,.3);border-radius:14px;background:#061722}
header{position:sticky;top:0;display:flex;justify-content:space-between;padding:14px;background:#092432}button{color:#cffafe;border:1px solid #155e75;border-radius:7px;background:#083344;padding:7px 12px}
.pet-toggle{display:flex;justify-content:space-between;align-items:center;padding:10px 16px;border-bottom:1px solid rgba(103,232,249,.16);font-size:13px}
pre{padding:16px;white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px}
</style>

