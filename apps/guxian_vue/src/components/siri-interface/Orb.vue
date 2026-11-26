<template>
  <div class="orb-container" @click="handleClick" @touchstart.prevent="handleClick">
    <div class="orb-outer-ring" :class="orbState"></div>
    <div class="orb" :class="orbState" :style="orbStyle">
      <div class="orb-core"></div>
      <div class="orb-ring" ref="orbRingEl"></div>
      <div class="orb-particles" v-if="orbState === 'thinking'">
        <span v-for="i in 6" :key="i" class="particle" :style="particleStyle(i)"></span>
      </div>
    </div>
    <p v-if="orbState === 'onboarding'" class="hint-text">轻触屏幕开始</p>
    <p v-if="orbState === 'offline'" class="hint-text offline-text">设备未连接</p>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onUnmounted, watch } from 'vue'
import { conversationStateMachine } from './core/ConversationStateMachine.js'

// orbState is a reactive ref synced from the conversation state machine
const orbState = ref(conversationStateMachine.state)
const amplitude = ref(0)

// sync orbState with state machine
const _unsubState = conversationStateMachine.on('stateChange', ({ to }) => {
  orbState.value = to
})

onUnmounted(() => {
  _unsubState()
})
const orbRingEl = ref(null)

// 状态 → 颜色映射
const ORB_VISUAL = {
  offline:     { color: '#3a3a3a', glow: 'rgba(58,58,58,0.3)' },
  connecting:  { color: '#5b6dff', glow: 'rgba(91,109,255,0.5)' },
  onboarding:  { color: '#4a9eff', glow: 'rgba(74,158,255,0.4)' },
  idle:        { color: '#4a9eff', glow: 'rgba(74,158,255,0.4)' },
  listening:   { color: '#00e0c6', glow: 'rgba(0,224,198,0.6)' },
  thinking:    { color: '#a855f7', glow: 'rgba(168,85,247,0.6)' },
  answering:   { color: '#34d399', glow: 'rgba(52,211,153,0.5)' },
  rendering:   { color: '#34d399', glow: 'rgba(52,211,153,0.7)' },
}

const orbStyle = computed(() => {
  const visual = ORB_VISUAL[orbState.value] || ORB_VISUAL.offline
  return {
    backgroundColor: visual.color,
    boxShadow: `0 0 30px 8px ${visual.glow}`,
  }
})

// 粒子样式（thinking 态用）
function particleStyle(i) {
  const angle = (i - 1) * 60 // 均匀分布6个粒子
  return {
    transform: `rotate(${angle}deg) translateX(55px)`,
    animationDelay: `${(i - 1) * 0.2}s`,
  }
}

// 点击处理（onboarding 破冰）
async function handleClick() {
  if (orbState.value === 'onboarding') {
    // 通知 useOrbState 执行破冰
    window.dispatchEvent(new CustomEvent('siri:userGesture'))
  }
}

// listening 态：音量振幅驱动光环缩放
watch(amplitude, (val) => {
  if (orbRingEl.value && orbState.value === 'listening') {
    const scale = 1 + val * 0.4 // 1.0 ~ 1.4
    orbRingEl.value.style.transform = `scale(${scale})`
  }
})
</script>

<style scoped>
.orb-container {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  user-select: none;
  position: relative;
}

.orb {
  width: 120px;
  height: 120px;
  border-radius: 50%;
  position: relative;
  transition: background-color 0.6s ease, box-shadow 0.6s ease;
  display: flex;
  align-items: center;
  justify-content: center;
}

.orb-core {
  width: 60px;
  height: 60px;
  border-radius: 50%;
  background: rgba(255, 255, 255, 0.25);
  backdrop-filter: blur(4px);
}

.orb-ring {
  position: absolute;
  width: 140px;
  height: 140px;
  border-radius: 50%;
  border: 2px solid currentColor;
  opacity: 0.4;
  transition: transform 0.05s linear;
}

.orb-outer-ring {
  position: absolute;
  width: 160px;
  height: 160px;
  border-radius: 50%;
  border: 1px solid currentColor;
  opacity: 0.15;
}

/* ── 状态动效 ─────────────────────────────── */

/* idle / onboarding: 呼吸 */
.orb.idle,
.orb.onboarding {
  animation: breathing 3s ease-in-out infinite;
}
.orb.onboarding {
  animation-duration: 4s;
}

@keyframes breathing {
  0%, 100% { transform: scale(1); opacity: 0.85; }
  50%       { transform: scale(1.08); opacity: 1; }
}

/* connecting: 旋转 */
.orb.connecting {
  animation: spin-glow 1.5s linear infinite;
}
.orb-outer-ring.connecting {
  animation: spin-ring 2s linear infinite;
  opacity: 0.3;
}

@keyframes spin-glow {
  0%   { transform: rotate(0deg); }
  100% { transform: rotate(360deg); }
}
@keyframes spin-ring {
  0%   { transform: rotate(0deg); }
  100% { transform: rotate(-360deg); }
}

/* listening: 振幅响应（由 JS 控制 orb-ring scale） */
.orb.listening {
  animation: listening-pulse 0.8s ease-in-out infinite alternate;
}
@keyframes listening-pulse {
  from { opacity: 0.9; }
  to   { opacity: 1; }
}

/* thinking: 粒子轨道 */
.orb.thinking {
  animation: thinking-glow 1.2s ease-in-out infinite;
}
@keyframes thinking-glow {
  0%, 100% { box-shadow: 0 0 20px 4px rgba(168,85,247,0.5); }
  50%       { box-shadow: 0 0 40px 12px rgba(168,85,247,0.8); }
}

.orb-particles {
  position: absolute;
  width: 100%;
  height: 100%;
  top: 0; left: 0;
}
.particle {
  position: absolute;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #a855f7;
  top: 50%; left: 50%;
  margin: -4px 0 0 -4px;
  animation: particle-orbit 1.5s linear infinite;
  opacity: 0.8;
}
@keyframes particle-orbit {
  0%   { opacity: 0; }
  20%  { opacity: 1; }
  80%  { opacity: 1; }
  100% { opacity: 0; }
}

/* answering: 柔光 */
.orb.answering {
  animation: gentle-glow 2s ease-in-out infinite;
}
@keyframes gentle-glow {
  0%, 100% { box-shadow: 0 0 20px 4px rgba(52,211,153,0.4); }
  50%       { box-shadow: 0 0 40px 16px rgba(52,211,153,0.6); }
}

/* rendering: 外扩光圈 */
.orb.rendering {
  animation: expand-ring 1s ease-out infinite;
}
.orb-outer-ring.rendering {
  animation: outer-expand 1s ease-out infinite;
}
@keyframes expand-ring {
  0%   { transform: scale(1); }
  50%  { transform: scale(1.05); }
  100% { transform: scale(1); }
}
@keyframes outer-expand {
  0%   { transform: scale(1); opacity: 0.3; }
  100% { transform: scale(1.3); opacity: 0; }
}

/* offline: 变暗 */
.orb.offline {
  animation: slow-dim 4s ease-in-out infinite;
}
@keyframes slow-dim {
  0%, 100% { opacity: 0.6; }
  50%       { opacity: 0.35; }
}

/* hint text */
.hint-text {
  margin-top: 20px;
  color: rgba(255,255,255,0.7);
  font-size: 14px;
  letter-spacing: 0.05em;
  text-align: center;
}
.offline-text {
  color: rgba(180,180,180,0.5);
  font-size: 12px;
}
</style>
