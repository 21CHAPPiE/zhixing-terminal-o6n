<template>
  <div class="debug-app">
    <h1>Hydro Pet 手动测试台</h1>
    <p class="hint">
      这是一个独立的调试页面，不经过 Rock5A 后端 WS，所有状态都是本页按钮手动模拟的。
      角色渲染逻辑和真实终端页面（TerminalApp.vue）用的是同一个 HydroPetCanvas.vue 组件。
    </p>

    <section class="stage">
      <HydroPetCanvas ref="pet" />
    </section>

    <section class="readout">
      <strong>当前状态</strong>
      <dl>
        <div><dt>manualEnabled</dt><dd>{{ live.manualEnabled }}</dd></div>
        <div><dt>connected</dt><dd>{{ live.connected }}</dd></div>
        <div><dt>presentation</dt><dd>{{ live.presentation }}</dd></div>
        <div><dt>degraded</dt><dd>{{ live.degraded }}</dd></div>
        <div><dt>hasImage</dt><dd>{{ live.hasImage }}</dd></div>
        <div><dt>hasRig</dt><dd>{{ live.hasRig }}</dd></div>
      </dl>
    </section>

    <section class="controls">
      <h2>手部追踪</h2>
      <div class="row">
        <button @click="track(0.1, 0.1)">左上</button>
        <button @click="track(0.9, 0.1)">右上</button>
        <button @click="track(0.5, 0.5)">中心</button>
        <button @click="track(0.1, 0.9)">左下</button>
        <button @click="track(0.9, 0.9)">右下</button>
        <button @click="clearHand">松开手（回中）</button>
      </div>

      <h2>连接状态</h2>
      <div class="row">
        <button @click="setConnected(true)">模拟已连接</button>
        <button @click="setConnected(false)">模拟离线</button>
      </div>

      <h2>降级 / 开关</h2>
      <div class="row">
        <button @click="setDegraded(true)">触发降级（只剩色块）</button>
        <button @click="setDegraded(false)">恢复正常渲染</button>
        <button @click="toggleManual">开关角色动画（等价于诊断面板里的开关）</button>
      </div>

      <h2>连续追踪演示</h2>
      <div class="row">
        <button @click="startOrbit" :disabled="orbiting">开始画圈追踪</button>
        <button @click="stopOrbit" :disabled="!orbiting">停止</button>
      </div>
    </section>
  </div>
</template>

<script>
import HydroPetCanvas from './components/web-terminal/HydroPetCanvas.vue'
import { hydroPetToggleState, setHydroPetEnabled } from './services/hydroPetToggle.js'

export default {
  name: 'HydroPetDebugApp',
  components: { HydroPetCanvas },
  data() {
    return {
      orbiting: false,
      live: {
        manualEnabled: hydroPetToggleState.enabled,
        connected: false,
        presentation: 'idle',
        degraded: false,
        hasImage: false,
        hasRig: false,
      },
      _orbitTimer: null,
      _pollTimer: null,
      _holdTimer: null,
    }
  },
  mounted() {
    // Poll the component's internal state each frame so the readout panel stays live —
    // this is a debug harness, reaching into "private" (_-prefixed) fields is fine here.
    this._pollTimer = setInterval(() => {
      const pet = this.$refs.pet
      if (!pet) return
      this.live.manualEnabled = hydroPetToggleState.enabled
      this.live.connected = pet.connected
      this.live.presentation = pet.presentation
      this.live.degraded = pet.degraded
      this.live.hasImage = !!pet._image
      this.live.hasRig = !!pet._rig
    }, 200)
  },
  beforeDestroy() {
    if (this._pollTimer) clearInterval(this._pollTimer)
    if (this._holdTimer) clearInterval(this._holdTimer)
    this.stopOrbit()
  },
  methods: {
    // Low-level, no side effects on timers — safe to call from both a button handler and
    // the orbit loop's own interval.
    _feedHand(x, y) {
      const pet = this.$refs.pet
      if (!pet) return
      pet.connected = true
      pet._pendingHands = [{ trackId: 1, timestamp: performance.now() / 1000, center: [x, y] }]
    },
    track(x, y) {
      // A single injected hand frame only holds for ~1s (250ms grace + 800ms ease back to
      // center — see TargetSelector), then the gaze relaxes to center on its own, same as a
      // real momentary hand appearance would. That's correct for the real WS feed (which
      // re-sends every frame) but reads as "doesn't respond" from a single button click, so
      // this harness re-feeds the same target every tick until a different button is pressed.
      this.stopOrbit()
      if (this._holdTimer) clearInterval(this._holdTimer)
      this._feedHand(x, y)
      this._holdTimer = setInterval(() => this._feedHand(x, y), 60)
    },
    clearHand() {
      if (this._holdTimer) clearInterval(this._holdTimer)
      this._holdTimer = null
      this.stopOrbit()
      const pet = this.$refs.pet
      if (!pet) return
      pet._pendingHands = []
    },
    setConnected(value) {
      const pet = this.$refs.pet
      if (!pet) return
      pet.connected = value
    },
    setDegraded(value) {
      const pet = this.$refs.pet
      if (!pet) return
      pet.degraded = value
    },
    toggleManual() {
      setHydroPetEnabled(!hydroPetToggleState.enabled)
    },
    startOrbit() {
      if (this.orbiting) return
      if (this._holdTimer) clearInterval(this._holdTimer)
      this._holdTimer = null
      this.orbiting = true
      const t0 = performance.now()
      this._orbitTimer = setInterval(() => {
        const t = (performance.now() - t0) / 1000
        const x = 0.5 + 0.4 * Math.cos(t)
        const y = 0.5 + 0.4 * Math.sin(t)
        this._feedHand(x, y)
      }, 60)
    },
    stopOrbit() {
      this.orbiting = false
      if (this._orbitTimer) clearInterval(this._orbitTimer)
      this._orbitTimer = null
    },
  },
}
</script>

<style>
body { margin: 0; background: #050d16; color: #e6fbff; font-family: system-ui, sans-serif; }
</style>
<style scoped>
.debug-app { max-width: 720px; margin: 0 auto; padding: 24px; }
.hint { color: rgba(230,251,255,.66); font-size: 13px; line-height: 1.6; }
.stage { display: grid; place-items: center; padding: 30px; margin: 16px 0; border: 1px solid rgba(103,232,249,.2); border-radius: 16px; background: rgba(8,34,45,.5); min-height: 260px; }
.readout dl { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; padding: 0; margin: 8px 0 20px; }
.readout div { padding: 8px 10px; border-radius: 8px; background: rgba(255,255,255,.04); display: flex; justify-content: space-between; }
.readout dt { color: rgba(230,251,255,.55); }
.readout dd { margin: 0; font-family: monospace; }
.controls h2 { font-size: 14px; margin: 18px 0 8px; color: #67e8f9; }
.row { display: flex; flex-wrap: wrap; gap: 8px; }
button { color: #cffafe; border: 1px solid #155e75; border-radius: 7px; background: #083344; padding: 8px 14px; cursor: pointer; }
button:hover { background: #0e7490; }
button:disabled { opacity: .4; cursor: not-allowed; }
</style>
