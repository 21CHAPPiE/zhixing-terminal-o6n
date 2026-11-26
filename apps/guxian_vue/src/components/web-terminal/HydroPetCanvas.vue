<template>
  <div
    class="hydro-pet"
    :class="{ hidden: !manualEnabled }"
    @click="onTouch"
    @touchstart.passive="onTouch"
  >
    <canvas ref="canvas" :width="canvasSize" :height="canvasSize" aria-hidden="true"></canvas>
    <transition name="bubble-fade">
      <div v-if="bubbleText" class="speech-bubble">{{ bubbleText }}</div>
    </transition>
  </div>
</template>

<script>
import { BlinkAnimator, MotionSmoother, TargetSelector } from '../../services/hydroPetKinematics.js'
import { HydroPetGestureFeed } from '../../services/hydroPetGestureFeed.js'
import { hydroPetToggleState } from '../../services/hydroPetToggle.js'

const SPRITE_URL = `${process.env.BASE_URL}hydro_pet/character_sprites.png`

const TARGET_FPS = Number(process.env.VUE_APP_HYDRO_PET_FPS || 15)
const FRAME_INTERVAL_MS = 1000 / Math.max(1, TARGET_FPS)

// [col, row] 对应 composed 精灵图（2列×4行，身体已锁定在 IDLE）
const FRAME = {
  IDLE:            [0, 0],
  BLINK:           [1, 0],
  TALK_OPEN:       [0, 1],
  TALK_CLOSED:     [1, 1],
  LOOK_LEFT:       [0, 2],
  LOOK_RIGHT:      [1, 2],
  TOUCH_HAPPY:     [0, 3],
  TOUCH_SURPRISED: [1, 3],
}

const TRACKING_CONFIG = {
  graceS: 0.25,
  returnS: 0.8,
  gazeResponseS: 0.14,
  headResponseS: 0.24,
  deadZone: 0.02,
  maxTiltDegrees: 6.0,
}

const DEGRADE_RATIO = 0.9
const RECOVER_RATIO = 0.97
const DEGRADE_STREAK_REQUIRED = 2

const TOUCH_BUBBLES_HAPPY = [
  '你好呀～', '在看我呢？', '有什么我能帮你的？',
  '今天天气不错哦', '水利数据一切正常',
]
const TOUCH_BUBBLES_SURPRISED = [
  '哎呀！', '！！', '好突然啊～', '别戳我啦',
]

export default {
  name: 'HydroPetCanvas',
  inject: {
    voiceService: { from: 'voiceService', default: null },
  },
  data() {
    return {
      canvasSize: 640,
      connected: false,
      degraded: false,
      bubbleText: '',
    }
  },
  computed: {
    manualEnabled() {
      return hydroPetToggleState.enabled
    },
  },
  created() {
    this._pendingHands = []
    this._fpsBaseline = null
    this._fpsBelowStreak = 0
    this._fpsAboveStreak = 0
    this._lastDrawTime = 0
    this._degradedBadgeDrawn = false
    this._rafHandle = null
    this._sprite = null
    this._frameW = 443
    this._frameH = 443
    this._talkTimer = 0
    this._touchCooldown = false
    this._touchActive = false
    this._bubbleTimer = null
    // 当前帧 + 防抖
    this._currentFrame = FRAME.IDLE
    this._currentFrameStartTs = 0
    this._pendingFrame = FRAME.IDLE
    this._pendingFrameTs = 0
    this._gazeDir = 0        // -1=left  0=center  1=right（迟滞）
    this._drawFrame = FRAME.IDLE
    // 每帧对齐偏移（帧坐标系 443px，校准工具量出）
    this._FRAME_OFFSETS = {
      IDLE:            { dx:  0, dy: 0 },
      BLINK:           { dx:  6, dy: 1 },
      TALK_OPEN:       { dx:  1, dy: 2 },
      TALK_CLOSED:     { dx: 11, dy: 0 },
      LOOK_LEFT:       { dx:  8, dy: 3 },
      LOOK_RIGHT:      { dx:  5, dy: 1 },
      TOUCH_HAPPY:     { dx: -2, dy: 4 },
      TOUCH_SURPRISED: { dx:  6, dy: 6 },
    }
    // 帧切换透明度过渡
    this._fromFrame = FRAME.IDLE
    this._toFrame   = FRAME.IDLE
    this._crossfadeT = 1.0
    this._crossfadeStartTs = 0
    this._CROSSFADE_DUR = 0.12        // 默认过渡时长 120ms
    this._crossfadeActiveDur = 0.12   // 当前过渡实际时长（眨眼用 60ms）
    this.selector = new TargetSelector({
      graceS: TRACKING_CONFIG.graceS,
      returnS: TRACKING_CONFIG.returnS,
      maxTiltDegrees: TRACKING_CONFIG.maxTiltDegrees,
    })
    this.motion = new MotionSmoother(
      TRACKING_CONFIG.gazeResponseS,
      TRACKING_CONFIG.headResponseS,
      TRACKING_CONFIG.deadZone,
    )
    this.blink = new BlinkAnimator({ now: performance.now() / 1000 })
  },
  async mounted() {
    this._loadSprite()
    this.feed = new HydroPetGestureFeed()
      .onHands((hands) => { this._pendingHands = hands })
      .onGestureFps((fps) => this._onGestureFps(fps))
      .onConnectionChange((connected) => { this.connected = connected })
    this.feed.start()
    this._startBoardSpeechPoll()
    this._rafHandle = requestAnimationFrame(this._loop)
  },
  beforeDestroy() {
    if (this._rafHandle) cancelAnimationFrame(this._rafHandle)
    if (this.feed) this.feed.stop()
    if (this._boardPollTimer) clearTimeout(this._boardPollTimer)
    this._boardPollStopped = true
    if (this._bubbleTimer) clearTimeout(this._bubbleTimer)
  },
  methods: {
    async _loadSprite() {
      try {
        const img = await new Promise((resolve, reject) => {
          const i = new Image()
          i.onload = () => resolve(i)
          i.onerror = () => reject(new Error('sprite load failed'))
          i.src = SPRITE_URL
        })
        this._sprite = img
        this._frameW = Math.round(img.naturalWidth / 2)
        this._frameH = Math.round(img.naturalHeight / 4)
      } catch (e) {
        if (process.env.NODE_ENV !== 'production') console.warn('hydro pet sprite unavailable', e)
      }
    },
    _onGestureFps(fps) {
      if (!(fps > 0)) return
      if (this._fpsBaseline === null) { this._fpsBaseline = fps; return }
      if (fps < this._fpsBaseline * DEGRADE_RATIO) {
        this._fpsBelowStreak += 1; this._fpsAboveStreak = 0
        if (this._fpsBelowStreak >= DEGRADE_STREAK_REQUIRED) this.degraded = true
      } else if (fps >= this._fpsBaseline * RECOVER_RATIO) {
        this._fpsAboveStreak += 1; this._fpsBelowStreak = 0
        if (this._fpsAboveStreak >= DEGRADE_STREAK_REQUIRED) this.degraded = false
      } else {
        this._fpsBelowStreak = 0; this._fpsAboveStreak = 0
      }
    },
    // Mouth follows the real board speaker: /api/local-speech/playback-state is 'playing'
    // only while PCM is written, so the pet talks with the sound and stops within one poll
    // after a cancel/wave, whichever page owns voice. Falls back to the local flag.
    _startBoardSpeechPoll() {
      this._boardSpeaking = false
      this._boardStateAvailable = false
      this._boardPollStopped = false
      const poll = async () => {
        if (this._boardPollStopped) return
        try {
          const response = await fetch('/api/local-speech/playback-state', { cache: 'no-store' })
          if (response.ok) {
            const state = await response.json()
            this._boardStateAvailable = true
            this._boardSpeaking = state.speaking === true
          } else {
            this._boardStateAvailable = false
          }
        } catch (_) {
          this._boardStateAvailable = false
        }
        if (!this._boardPollStopped) this._boardPollTimer = setTimeout(poll, 150)
      }
      poll()
    },
    _isSpeaking() {
      const voice = this.voiceService
      const local = Boolean(voice && voice.isSpeaking)
      if (!this._boardStateAvailable) return local
      // On the voice-owner page a local stop (cancel, wave) must close the mouth at once.
      if (voice && voice.isVoiceOwner && !local) return false
      return this._boardSpeaking
    },
    _loop(timestampMs) {
      this._rafHandle = requestAnimationFrame(this._loop)
      if (!this.manualEnabled) return
      if (this.degraded) {
        if (!this._degradedBadgeDrawn) { this._drawDegradedBadge(); this._degradedBadgeDrawn = true }
        return
      }
      this._degradedBadgeDrawn = false
      if (timestampMs - this._lastDrawTime < FRAME_INTERVAL_MS) return
      this._lastDrawTime = timestampMs
      this._tick(timestampMs / 1000)
    },
    _drawDegradedBadge() {
      const canvas = this.$refs.canvas
      if (!canvas) return
      const ctx = canvas.getContext('2d')
      const size = this.canvasSize
      ctx.clearRect(0, 0, size, size)
      const diameter = size * 0.22
      ctx.fillStyle = 'rgba(255,190,70,0.75)'
      ctx.beginPath()
      ctx.arc(size / 2, size / 2, diameter / 2, 0, Math.PI * 2)
      ctx.fill()
    },
    _pickFrame(now, gazeX, tracking) {
      // 说话优先
      const speaking = this._isSpeaking()
      if (speaking) {
        this._talkTimer += 1
        this._gazeDir = 0
        return this._talkTimer % 4 < 2 ? FRAME.TALK_OPEN : FRAME.TALK_CLOSED
      }
      this._talkTimer = 0

      // 眨眼
      const blink = this.blink.step(now, false, !this.connected)
      if (blink > 0.1 || (this._currentFrame === FRAME.BLINK && blink > 0.0)) {
        this._gazeDir = 0
        return FRAME.BLINK
      }

      // 视线迟滞：进入 LOOK 需 |gazeX|>0.30，退出需 |gazeX|<0.12
      if (tracking) {
        if (this._gazeDir === -1) {
          if (gazeX > -0.12) this._gazeDir = 0
        } else if (this._gazeDir === 1) {
          if (gazeX < 0.12) this._gazeDir = 0
        } else {
          if (gazeX < -0.30) this._gazeDir = -1
          else if (gazeX > 0.30) this._gazeDir = 1
        }
        if (this._gazeDir === -1) return FRAME.LOOK_LEFT
        if (this._gazeDir === 1) return FRAME.LOOK_RIGHT
      } else {
        this._gazeDir = 0
      }

      return FRAME.IDLE
    },
    // LOOK/IDLE 之间防抖，避免在边界快速横跳
    _stableFrame(candidate, now) {
      const MIN_HOLD_S = 0.18
      if (candidate === this._currentFrame) {
        this._pendingFrame = candidate
        this._pendingFrameTs = now
        return this._currentFrame
      }
      if (candidate !== this._pendingFrame) {
        this._pendingFrame = candidate
        this._pendingFrameTs = now
      }
      if (now - this._pendingFrameTs >= MIN_HOLD_S) {
        this._currentFrame = candidate
        this._currentFrameStartTs = now
        this._pendingFrame = candidate
      }
      return this._currentFrame
    },
    _tick(now) {
      const hands = this._pendingHands
      this._pendingHands = []
      const target = this.selector.update(hands, now)
      const [gazeX] = this.motion.step(target.normalized, target.headTiltDegrees, now)
      const tracking = target.trackIds.length > 0

      const candidate = this._pickFrame(now, gazeX, tracking)
      // 说话/眨眼即时响应；LOOK/IDLE 之间防抖
      const instant = candidate === FRAME.TALK_OPEN || candidate === FRAME.TALK_CLOSED || candidate === FRAME.BLINK
      const frame = instant ? candidate : this._stableFrame(candidate, now)

      // 眨眼结束后同步回 IDLE 防止防抖残留
      if (this._currentFrame === FRAME.BLINK && candidate !== FRAME.BLINK) {
        this._currentFrame = FRAME.IDLE
        this._pendingFrame = FRAME.IDLE
        this._pendingFrameTs = now
      }

      // 触摸帧期间不被 _tick 覆盖
      if (!this._touchActive) {
        this._drawFrame = frame
      }
      // 帧变化时启动 crossfade（眨眼用更短时长）
      if (this._drawFrame !== this._toFrame) {
        this._fromFrame = this._toFrame
        this._toFrame = this._drawFrame
        this._crossfadeStartTs = now
        this._crossfadeT = 0.0
        const isBlink = this._toFrame === FRAME.BLINK || this._fromFrame === FRAME.BLINK
        this._crossfadeActiveDur = isBlink ? 0.06 : this._CROSSFADE_DUR
      } else {
        const t = Math.min(1.0, (now - this._crossfadeStartTs) / (this._crossfadeActiveDur || this._CROSSFADE_DUR))
        // smoothstep：开头和结尾慢，中间快，比线性更像真实动画
        this._crossfadeT = t * t * (3 - 2 * t)
      }
      this._draw(now)
    },
    _draw(now) {
      const canvas = this.$refs.canvas
      if (!canvas || !this._sprite) return
      const ctx = canvas.getContext('2d')
      const size = this.canvasSize
      ctx.clearRect(0, 0, size, size)

      const breathY = Math.sin((now * Math.PI * 2) / 4.8) * 2
      const scale = size / this._frameW

      const drawOneFrame = (f, alpha) => {
        const [col, row] = f
        const name = Object.keys(FRAME).find(k => FRAME[k] === f) || 'IDLE'
        const off = this._FRAME_OFFSETS[name] || { dx: 0, dy: 0 }
        ctx.save()
        ctx.globalAlpha = alpha
        ctx.translate(off.dx * scale, off.dy * scale + breathY)
        ctx.drawImage(
          this._sprite,
          col * this._frameW, row * this._frameH, this._frameW, this._frameH,
          0, 0, size, size,
        )
        ctx.restore()
      }

      if (this._crossfadeT < 1.0) {
        drawOneFrame(this._fromFrame, 1.0 - this._crossfadeT)
        drawOneFrame(this._toFrame,   this._crossfadeT)
      } else {
        drawOneFrame(this._toFrame, 1.0)
      }

      // 离线红点
      if (!this.connected) {
        const d = Math.max(9, size * 0.038)
        ctx.fillStyle = 'rgba(240,90,100,0.8)'
        ctx.beginPath()
        ctx.arc(size - d - 10 + d / 2, 10 + d / 2, d / 2, 0, Math.PI * 2)
        ctx.fill()
      }
    },
    onTouch() {
      if (this._touchCooldown) return
      this._touchCooldown = true
      this._touchActive = true

      const happy = Math.random() > 0.3
      const frame = happy ? FRAME.TOUCH_HAPPY : FRAME.TOUCH_SURPRISED
      const pool  = happy ? TOUCH_BUBBLES_HAPPY : TOUCH_BUBBLES_SURPRISED
      this._fromFrame = this._toFrame
      this._toFrame = frame
      this._drawFrame = frame
      this._crossfadeStartTs = performance.now() / 1000
      this._crossfadeT = 0.0
      this.bubbleText = pool[Math.floor(Math.random() * pool.length)]

      if (this._bubbleTimer) clearTimeout(this._bubbleTimer)
      this._bubbleTimer = setTimeout(() => {
        this.bubbleText = ''
        this._touchActive = false
        this._touchCooldown = false
        this._bubbleTimer = null
      }, 1200)
    },
  },
}
</script>

<style scoped>
.hydro-pet {
  display: grid;
  place-items: center;
  position: relative;
  cursor: pointer;
  user-select: none;
}
.hydro-pet.hidden { display: none; }
canvas { width: min(70vw, 460px); height: auto; aspect-ratio: 1; }

.speech-bubble {
  position: absolute;
  top: 6%;
  left: 50%;
  transform: translateX(-50%);
  background: rgba(8, 34, 45, 0.88);
  border: 1px solid rgba(103, 232, 249, 0.4);
  border-radius: 18px;
  padding: 8px 16px;
  color: #cffafe;
  font-size: 15px;
  white-space: nowrap;
  pointer-events: none;
  z-index: 10;
}
.speech-bubble::after {
  content: '';
  position: absolute;
  bottom: -10px;
  left: 50%;
  transform: translateX(-50%);
  border: 5px solid transparent;
  border-top-color: rgba(103, 232, 249, 0.4);
}

.bubble-fade-enter-active, .bubble-fade-leave-active { transition: opacity 0.25s; }
.bubble-fade-enter, .bubble-fade-leave-to { opacity: 0; }
</style>
