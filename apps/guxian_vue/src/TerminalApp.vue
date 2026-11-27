<template>
  <div id="rock5a-terminal-app">
    <Rock5aTerminalShell
      ref="shell"
      @keyboard-submit="sendAssistantTranscript"
      :terminal-status="terminalStatus"
      :build-info="buildInfo"
    >
      <main class="terminal-home">
        <section id="hydro-pet-container" class="pet-stage" aria-label="水利助手容器">
          <HydroPetCanvas v-if="hydroPetEnabled" />
          <div v-else class="water-mark" aria-hidden="true">水</div>
          <div>
            <p class="eyebrow">知行终端 · O6N 本地</p>
            <h1>水利智能协作终端</h1>
            <p class="lead">{{ interaction.protocolReady ? '已就绪：握拳唤醒，直接说出你的问题。' : '正在连接助手…' }}</p>
            <p role="status" class="status-line">控制 {{ stateLabel(interaction.control) }} · 音频 {{ stateLabel(interaction.audio) }}</p>
            <p v-if="interaction.error" role="alert">{{ interaction.error }}</p>
          </div>
        </section>

        <section class="quick-guide" aria-label="终端功能">
          <button type="button" class="guide-card" @click="openShell('drawer', 'about')">
            <strong>设备状态</strong>
            <span>CPU、内存、温度、摄像头、麦克风、网络</span>
          </button>
          <button type="button" class="guide-card" @click="openShell('drawer', 'wifi')">
            <strong>Wi‑Fi 管理</strong>
            <span>扫描、连接、断开无线网络</span>
          </button>
          <button type="button" class="guide-card" @click="openShell('keyboard')">
            <strong>触摸输入</strong>
            <span>屏幕键盘，输入问题发给助手</span>
          </button>
        </section>

        <section v-if="localSpeechEnabled" class="speech-panel" aria-label="本地文件语音">
          <label>离线语音文件（WAV，最多180秒）
            <input type="file" accept="audio/wav,.wav" @change="transcribeFile" />
          </label>
          <button @click="cancelSpeech">取消语音</button>
          <p role="status">{{ localSpeechStatus }}</p>
          <p v-if="streamingPartial" aria-live="polite">识别中：{{ streamingPartial }}</p>
          <p v-if="streamingFinal">最终结果：{{ streamingFinal }}</p>
        </section>
        <section class="task-panel" aria-label="任务反馈" aria-live="polite">
          <p v-if="interaction.thought">思考过程：{{ interaction.thought }}</p>
          <ol v-if="interaction.plan && interaction.plan.steps" class="plan-steps" aria-label="动作计划">
            <li v-for="step in interaction.plan.steps" :key="step.index" :class="'plan-' + step.status">
              {{ step.label }} · {{ step.statusLabel }}
            </li>
          </ol>
          <p v-if="interaction.task">任务 {{ interaction.task.taskId }}：{{ interaction.task.summary || interaction.task.state }}</p>
          <div v-if="interaction.confirmation" class="confirm-card">
            <p>{{ interaction.confirmation.humanReadableSummary }}</p>
            <p class="confirm-hint">说“继续”确认 · 说“取消”放弃</p>
            <button @click="confirmTask(true)">确认执行</button>
            <button @click="confirmTask(false)">取消</button>
          </div>
          <button :disabled="!interaction.protocolReady || !interaction.task || !interaction.task.actionName || interaction.task.state !== 'COMPLETED'" @click="undoTask">撤销上一步</button>
          <button :disabled="interaction.protocolReady" @click="retryAssistant">重试助手连接</button>
        </section>
        <SmartOrb ref="orb" @speech-transcript="sendAssistantTranscript" />
        <VirtualCursor
          v-if="gesturePointer && interaction.cursor"
          :visible="interaction.control === 'connected' && interaction.cursor.controlEnabled && !interaction.cursor.inactive"
          :x="interaction.cursor.x" :y="interaction.cursor.y"
          :label="interaction.cursor.gestureName || ''"
          :control-enabled="interaction.cursor.controlEnabled"
          :is-inactive="interaction.cursor.inactive"
          :is-clicking="interaction.cursor.clicking"
          :is-scrolling="interaction.cursor.scrolling"
        />
        <footer>
          <span>版本 {{ versionLabel }}</span>
          <span>诊断快捷键 Ctrl + Shift + D</span>
        </footer>
      </main>
    </Rock5aTerminalShell>
  </div>
</template>

<script>
import Rock5aTerminalShell from './components/web-terminal/Rock5aTerminalShell.vue'
import HydroPetCanvas from './components/web-terminal/HydroPetCanvas.vue'
import SmartOrb from './components/SmartOrb.vue'
import VirtualCursor from './components/VirtualCursor.vue'
import { VoiceService } from './services/voiceService.js'
import { GestureService } from './services/gestureService.js'
import { getRock5aDeviceSession } from './services/rock5aDeviceSession.js'
import { connectionContextToDevice } from './services/rock5aConnectionContext.js'
import { getAssistantClient, connectAssistantClient, disconnectAssistantClient } from './services/assistantClient.js'
import { TerminalInteraction, localTerminalContext } from './services/terminalInteraction.js'
import { VoiceStateReporter } from './services/voiceStateSync.js'
import { fetchBuildInfo } from './utils/buildInfo.js'

export default {
  name: 'Rock5aLocalTerminalApp',
  components: { Rock5aTerminalShell, HydroPetCanvas, SmartOrb, VirtualCursor },
  provide() {
    return { voiceService: this.voice, gestureService: this.gesture,
      terminalSession: this.terminalSession, assistantClient: this.assistant }
  },
  data() {
    const terminalSession = getRock5aDeviceSession()
    return {
      terminalSession,
      voice: new VoiceService({ session: terminalSession, halfDuplex: true }),
      // Touch terminal: air gestures only wake voice / interrupt speech here; pointer control is the dashboard's.
      gesture: new GestureService({ session: terminalSession, domPointer: false }),
      gesturePointer: false,
      assistant: getAssistantClient(),
      interaction: { protocolReady: false, control: 'offline', audio: 'idle',
        error: '', task: null, confirmation: null, cursor: null, awaitingReply: false, plan: null },
      buildInfo: {
        appVersion: 'unknown',
        gitCommit: 'unknown',
        gitBranch: 'unknown',
        buildMode: 'unknown',
      },
      terminalStatus: {},
      localSpeechEnabled: false,
      streamingPartial: '', streamingFinal: '',
      localSpeechStatus: '文件识别不代表麦克风已验证。',
    }
  },
  computed: {
    hydroPetEnabled() {
      return process.env.VUE_APP_HYDRO_PET_ENABLED === 'true'
    },
    versionLabel() {
      const commit = String(this.buildInfo.gitCommit || 'unknown')
      return `${this.buildInfo.appVersion || 'unknown'} · ${
        commit === 'unknown' ? commit : commit.slice(0, 12)
      }`
    },
  },
  mounted() {
    this.loadBuildInfo()
    this._interaction = new TerminalInteraction({
      session: this.terminalSession, voice: this.voice, gesture: this.gesture,
      assistant: this.assistant, connectAssistant: connectAssistantClient,
      disconnectAssistant: disconnectAssistantClient,
      context: localTerminalContext(window.location),
      connectMedia: context => {
        const device = connectionContextToDevice(context)
        this.gesture.connect(context, device)
        this.voice.connect(context, device)
      },
      onChange: state => { this.interaction = state },
      onFeedback: feedback => {
        if (this.$refs.orb) this.$refs.orb.applyRuntimeFeedback(feedback)
      },
    })
    this._terminalUnsubscribe = this.terminalSession.subscribe('status', status => { this.terminalStatus = status })
    this._interaction.start()
    // Display only: tell the dashboard orb what voice is doing (only the voice-owner page reports).
    this._voiceStateReporter = new VoiceStateReporter({
      enabled: () => this.voice.isVoiceOwner,
      read: () => ({ speaking: this.voice.isSpeaking, confirming: Boolean(this.interaction.confirmation),
        thinking: Boolean(this.interaction.awaitingReply), listening: this.voice.isListening }),
      send: message => this.terminalSession.sendControl(JSON.stringify(message)),
    })
    this._voiceStateReporter.start()
    this.voice.onStreamingEvent(event => {
      const payload = event.payload || {}
      if (payload.event === 'partial') this.streamingPartial = payload.text
      if (payload.event === 'final' && payload.text) { this.streamingFinal = payload.text; this.streamingPartial = '' }
      if (payload.event === 'error' || event.type === 'error') this.localSpeechStatus = `流式识别失败：${payload.errorCode}`
    })
    fetch('/api/streaming-asr/health').then(r => r.ok ? r.json() : null).then(health => {
      if (health && health.enabled) {
        this.localSpeechEnabled = true
        this.voice.setStreamingSpeech(true)
        this.localSpeechStatus = health.ready ? '流式识别已连接，可按实时速率回放语音文件。' : '流式识别已启用，但模型服务未就绪。'
      }
    }).catch(() => {})
    fetch('/api/local-speech/health').then(r => r.ok ? r.json() : null).then(health => {
      if (health && health.enabled && health.mock === false) {
        this.localSpeechEnabled = true
        this.voice.setLocalSpeech(true)
        this.voice.setQueuedTTS(health.board_playback === true)
        this.localSpeechStatus = health.configured
          ? '本地CPU语音已配置；首次推理后确认模型就绪。'
          : '本地语音已启用，但模型或环境不完整。'
      }
    }).catch(() => {})
  },
  beforeDestroy() {
    if (this._terminalUnsubscribe) this._terminalUnsubscribe()
    if (this._voiceStateReporter) this._voiceStateReporter.stop()
    if (this._interaction) this._interaction.stop()
  },
  methods: {
    stateLabel(value) {
      return ({ connected: '已连接', connecting: '连接中', reconnecting: '重连中', offline: '离线',
        idle: '待机', streaming: '收音中', listening: '收音中', error: '异常' })[value] || value || '—'
    },
    cancelSpeech() {
      this.voice.stopListening(); this.voice.stopSpeaking()
      this.streamingPartial = ''; this.localSpeechStatus = '已取消。'
    },
    async transcribeFile(event) {
      const file = event.target.files && event.target.files[0]
      if (!file) return
      this.localSpeechStatus = '本地识别中…'
      try {
        const result = await this.voice.transcribeFile(file)
        this.localSpeechStatus = result ? (result.text || '未检测到语音。') : '已取消。'
      } catch (error) {
        this.localSpeechStatus = error.name === 'AbortError' ? '已取消。' : `识别失败：${error.message}`
      }
      event.target.value = ''
    },
    sendAssistantTranscript(text, language = 'zh', transcriptMetadata = null) {
      return transcriptMetadata ? this._interaction.submit(text, language, transcriptMetadata) : this._interaction.submit(text, language)
    },
    openShell(kind, tab) {
      const shell = this.$refs.shell
      if (!shell) return
      if (kind === 'keyboard') shell.openKeyboard()
      else shell.openDrawer(tab)
    },
    confirmTask(accepted) { return this._interaction.confirm(accepted) },
    undoTask() { return this._interaction.undo() },
    retryAssistant() { return this._interaction.connect() },
    async loadBuildInfo() {
      try {
        this.buildInfo = await fetchBuildInfo()
      } catch (error) {
        // The diagnostics panel keeps "unknown" visible instead of hiding a bad build.
        if (process.env.NODE_ENV !== 'production') {
          console.warn('无法读取本地终端 build-info.json', error)
        }
      }
    },
  },
}
</script>

<style>
* { box-sizing: border-box; }
html, body, #app, #rock5a-terminal-app { width: 100%; height: 100%; margin: 0; }
body {
  overflow: hidden;
  color: #e6fbff;
  background: #050d16;
  font-family: "Noto Sans CJK SC", "Microsoft YaHei", system-ui, sans-serif;
}
button, input, textarea { font: inherit; }
/* Touch kiosk: taps without delay, no double-tap/pinch zoom, no long-press text selection. */
html, body { touch-action: pan-x pan-y; -webkit-user-select: none; user-select: none; -webkit-touch-callout: none; }
input, textarea { -webkit-user-select: text; user-select: text; }
/* Demo: the orb, its bubble/panel and the offline WAV row are hidden visually only (DOM kept for tests/logic). */
#rock5a-terminal-app .smart-orb-root { display: none !important; }
</style>

<style scoped>
/* O6N 1920x1080 touch screen, CSS-only layout (DOM, ids and logic unchanged):
   left = digital human, right = title / live transcript / answer / status cards.
   Sizes: body/status >= 18px, buttons >= 20px (48px targets), subtitles >= 22px. */
.terminal-home {
  height: 100%;
  display: grid;
  grid-template-columns: minmax(460px, 34%) 1fr;
  grid-template-rows: auto auto minmax(0, 1fr) auto;
  column-gap: 48px;
  row-gap: 20px;
  padding: 40px 56px 36px;
  background: radial-gradient(ellipse 40% 60% at 18% 55%, rgba(34, 211, 238, .10), transparent 70%), #070d14;
  overflow: hidden;
}
.pet-stage { display: contents; }
.pet-stage > .hydro-pet, .pet-stage > .water-mark { grid-column: 1; grid-row: 1 / 5; align-self: center; justify-self: center; }
.pet-stage ::v-deep canvas { width: min(100%, 600px); -webkit-mask-image: linear-gradient(to bottom, #000 80%, transparent 99%); mask-image: linear-gradient(to bottom, #000 80%, transparent 99%); }
.pet-stage ::v-deep .speech-bubble { font-size: 20px; }
.pet-stage > div:last-child { grid-column: 2; grid-row: 1; align-self: end; padding-top: 8px; }
.water-mark {
  width: 240px;
  aspect-ratio: 1;
  display: grid;
  place-items: center;
  border-radius: 50%;
  color: #070d14;
  background: #22d3ee;
  font-size: 96px;
  font-weight: 700;
}
.eyebrow { margin: 0 0 10px; color: #22d3ee; font-size: 22px; font-weight: 600; letter-spacing: .08em; }
h1 { margin: 0; color: #f5fbff; font-size: 56px; font-weight: 700; line-height: 1.15; }
.lead { margin: 14px 0 0; color: #e6f4fa; font-size: 28px; line-height: 1.4; }
.status-line { display: inline-block; margin: 14px 0 0; padding: 6px 16px; border-radius: 999px; color: #9fb4c2; background: rgba(34, 211, 238, .08); font-size: 20px; }
.pet-stage [role="alert"] { margin: 10px 0 0; color: #fda4af; font-size: 22px; }
/* Live transcript (only while there is text). */
.speech-panel {
  grid-column: 2; grid-row: 2;
  display: flex; flex-wrap: wrap; gap: 8px;
  padding: 18px 26px;
  border-left: 6px solid #22d3ee;
  border-radius: 16px;
  background: #0b1a26;
  color: #e6f4fa;
}
.speech-panel:not(:has(p[aria-live])):not(:has(p:not([role]))) { display: none; }
.speech-panel p { margin: 0; flex-basis: 100%; color: #f5fbff; font-size: 30px; line-height: 1.4; overflow-wrap: anywhere; }
.speech-panel > label, .speech-panel > button, .speech-panel > p[role="status"] { display: none; }
.speech-panel input[type=file] { font-size: 18px; }
/* Assistant answer / task card. */
.task-panel {
  grid-column: 2; grid-row: 3;
  min-height: 0;
  overflow-y: auto;
  display: flex; flex-wrap: wrap; align-content: flex-start; gap: 14px 16px;
  padding: 26px 30px;
  border: 1px solid rgba(34, 211, 238, .18);
  border-radius: 20px;
  background: #0b1520;
  color: #e6f4fa;
  font-size: 22px;
}
.task-panel:not(:has(p, .confirm-card))::before {
  content: '握拳唤醒后直接说话\A识别的文字和助手的回答会显示在这里';
  white-space: pre-line;
  flex-basis: 100%;
  align-self: center;
  margin: auto 0;
  text-align: center;
  color: #5f7686;
  font-size: 26px;
  line-height: 1.7;
}
.task-panel:not(:has(p, .confirm-card)) { align-content: center; }
.task-panel p { margin: 0; flex-basis: 100%; line-height: 1.45; overflow-wrap: anywhere; }
.task-panel > p:first-child { color: #9fb4c2; font-size: 22px; }
.task-panel > p:nth-of-type(2), .task-panel > p:only-of-type { color: #f5fbff; font-size: 32px; }
.task-panel > button:disabled { display: none; }
/* Multi-step plan (AGENT_PLAN_ENABLED): one line per step with its status. */
.task-panel .plan-steps { flex-basis: 100%; margin: 0; padding-left: 1.6em; color: #cfe3ee; font-size: 24px; line-height: 1.5; }
.task-panel .plan-steps .plan-running, .task-panel .plan-steps .plan-confirming { color: #22d3ee; font-weight: 600; }
.task-panel .plan-steps .plan-failed, .task-panel .plan-steps .plan-expired, .task-panel .plan-steps .plan-cancelled { color: #fca5a5; }
.task-panel .plan-steps .plan-skipped { color: #5f7686; }
button {
  min-height: 56px;
  padding: 10px 28px;
  border: 1px solid rgba(34, 211, 238, .55);
  border-radius: 14px;
  color: #e6f4fa;
  background: rgba(34, 211, 238, .08);
  font-size: 22px;
  cursor: pointer;
}
.confirm-card {
  display: grid; gap: 14px; width: 100%;
  padding: 22px 26px;
  border: 2px solid #22d3ee;
  border-radius: 18px;
  background: #0b1f2a;
}
.confirm-card p { font-size: 30px; color: #f5fbff; }
.confirm-card .confirm-hint { color: #22d3ee; font-size: 26px; font-weight: 600; }
.confirm-card button { justify-self: start; }
/* Touch entry cards (>= 48px targets, pressed feedback). */
.quick-guide { grid-column: 2; grid-row: 4; display: grid; grid-template-columns: repeat(3, 1fr); gap: 16px; }
.quick-guide .guide-card {
  display: grid; align-content: center; justify-items: start; gap: 6px;
  min-height: 104px;
  padding: 16px 22px;
  border: 1px solid rgba(34, 211, 238, .35);
  border-radius: 16px;
  background: #0b1a26;
  text-align: left;
  -webkit-tap-highlight-color: transparent;
  transition: transform .08s ease, background-color .08s ease, border-color .08s ease;
}
.quick-guide .guide-card:active { transform: scale(.97); background: #0e3a4a; border-color: #22d3ee; }
.quick-guide strong { color: #f5fbff; font-size: 24px; }
.quick-guide span { color: #9fb4c2; font-size: 16px; line-height: 1.35; }
footer { display: none; }
@media (max-width: 1100px) {
  .terminal-home { grid-template-columns: 1fr; grid-template-rows: auto auto auto minmax(0, 1fr) auto; padding: 20px; }
  .pet-stage > .hydro-pet, .pet-stage > .water-mark { grid-column: 1; grid-row: 1; }
  .pet-stage ::v-deep canvas { width: 260px; }
  .pet-stage > div:last-child { grid-column: 1; grid-row: 2; }
  .speech-panel, .task-panel, .quick-guide { grid-column: 1; }
  .speech-panel { grid-row: 3; } .task-panel { grid-row: 4; } .quick-guide { grid-row: 5; grid-template-columns: 1fr; }
}
</style>
