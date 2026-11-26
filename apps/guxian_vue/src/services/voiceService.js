import { StreamingAsrClient } from './streamingAsrClient.js'
import { Rock5aAudioReceiver } from '@/utils/rock5a_audio.js'
import { getRock5aDeviceSession } from './rock5aDeviceSession.js'
import { connectionContextToDevice } from './rock5aConnectionContext.js'

// Which page owns the board microphone (ASR) and board speaker (TTS).
// Only one page may own voice; otherwise every open page would start its own ASR
// session on the same gesture and submit duplicate transcripts.
//   ?voice=owner  -> this page owns voice (e.g. laptop when no HDMI screen is attached)
//   ?voice=view   -> display only
//   default       -> owner only when opened on the board itself (loopback host),
//                    i.e. the HDMI kiosk page; remote browsers are display only.
// Without a browser location (Node tests) the page is treated as owner.
const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '::1', '[::1]'])

export function resolveVoiceOwner(location = (typeof window !== 'undefined' ? window.location : null)) {
  if (!location) return true
  let mode = ''
  try {
    mode = (new URLSearchParams(location.search || '').get('voice') || '').trim().toLowerCase()
  } catch (_) { /* malformed query: fall back to host rule */ }
  if (mode === 'owner') return true
  if (mode === 'view') return false
  return LOOPBACK_HOSTS.has(String(location.hostname || '').toLowerCase())
}

// vue.config.js 会把 VUE_APP_(TTS|ASR)_API_(KEY|SECRET|TOKEN|PASSWORD|URL)
// 从浏览器 bundle 里删除（防泄露，dev/build 都不例外），且讯飞 ASR 鉴权本来
// 就必须用 APISecret 做 HMAC 签名、不可能放浏览器。两者都固定走本地小代理
// tools/asr_sign_server.py（密钥只在那个 Python 进程里），不需要任何前端
// 环境变量。VUE_APP_LOCAL_PROXY_URL 可覆盖默认端口。
const LOCAL_PROXY_URL = (process.env.VUE_APP_LOCAL_PROXY_URL || 'http://127.0.0.1:8011').replace(/\/$/, '')
const ASR_SESSION_PATH = '/v1/audio/transcriptions/session'
const TTS_API_PATH = '/v1/audio/speech'
const TTS_MODEL = 'FunAudioLLM/CosyVoice2-0.5B'
const TTS_VOICE = 'FunAudioLLM/CosyVoice2-0.5B:anna'

function asrSignEndpoint(path) {
  return `${LOCAL_PROXY_URL}${path}`
}

function ttsEndpoint(path) {
  return `${LOCAL_PROXY_URL}${path}`
}

export function speechSummary(reply, speech) {
  const value = typeof speech === 'string' && speech.trim()
    ? speech.trim() : (typeof reply === 'string' ? reply.trim() : '').split(/(?<=[。！？!?；;\n])/)[0]
  return Array.from(value).slice(0, 50).join('')
}

function sameRock5aEndpoint(left, right) {
  if (!left || !right) return false
  const leftSecure = left.secure === true || left.ws_protocol === 'wss'
  const rightSecure = right.secure === true || right.ws_protocol === 'wss'
  return (left.ip || left.host) === (right.ip || right.host)
    && (left.port || 8770) === (right.port || 8770)
    && (left.audio_port || 8771) === (right.audio_port || 8771)
    && (left.control_path || '') === (right.control_path || '')
    && (left.audio_path || '') === (right.audio_path || '')
    && (left.token || '') === (right.token || '')
    && leftSecure === rightSecure
}

export class VoiceService {
  constructor(options = {}) {
    const injectedSession = options && typeof options.getStatus === 'function'
      ? options
      : options.session
    this._localSpeech = options.localSpeech === true
    this._streamingEnabled = false
    this._streamingClient = null
    this._streamingEventCb = null
    this._streamFileToken = 0
    this._fileAsrAbort = null
    this._fileAsrToken = 0
    this._halfDuplex = options.halfDuplex === true
    // Exactly one page owns the board mic/speaker; see voiceOwner.js.
    this._voiceOwner = typeof options.voiceOwner === 'boolean' ? options.voiceOwner : resolveVoiceOwner()
    this._session = injectedSession || getRock5aDeviceSession()
    this._sessionOwner = Symbol('voice-service')
    this._listeningAudioOwner = Symbol('voice-listening')
    this._ttsAudioOwner = Symbol('voice-tts')
    this._sessionUnsubscribers = []
    this._device = null
    this._connectionContext = null
    this._rock5a = this._session // Compatibility for callers that only inspect the field.
    this._audioReceiver = null
    this._xfWebSocket = null
    this._asrAppId = ''
    this._ttsAudioCtx = null
    this._ttsSource = null
    this._ttsAbortController = null
    this._isListening = false
    this._isSpeaking = false
    this._queuedTTS = false
    this._queuedOwner = `tts-${Date.now()}-${Math.random().toString(16).slice(2)}`
    this._queuedSequence = 0
    this._bargeOnly = false
    this._speechSuppressed = false
    this._listeningStartPromise = null
    this._listeningStartToken = 0
    this._ttsAudioReleaseTimer = null
    this._pendingTtsRequestId = null
    this._speakingToken = 0
    this._recognizedCb = null
    this._submitCb = null
    this._llmCb = null
    this._commandCb = null
    this._executeCb = null
    this._stoppedCb = null  // 当 STT 自动停止时通知 SmartOrb 同步状态
    // 新增：TTS 音频是否通过 Rock5A/ReSpeaker 播放
    this._useRock5aTTS = !this._localSpeech
    // 调试统计
    this._audioChunksReceived = 0
    this._framesSentToSTT = 0
  }

  connect(context, compatibilityDevice = null) {
    const device = compatibilityDevice
      || (context && context.controlWsUrl ? connectionContextToDevice(context) : context)
    if (!device) return { ok: false, reason: 'device_required' }
    if (this._device && !sameRock5aEndpoint(this._device, device)) this.disconnect()
    this._device = device
    this._connectionContext = context && context.controlWsUrl ? context : null
    if (!this._audioReceiver) this._audioReceiver = new Rock5aAudioReceiver()
    this._audioChunksReceived = 0
    this._subscribeToSession()
    this._session.acquire(device, this._sessionOwner, { audio: false })
    // 定期输出音频接收统计
    if (!this._statsTimer) {
      this._statsTimer = setInterval(() => {
        if (this._audioChunksReceived > 0 || this._framesSentToSTT > 0) {
          console.log(`[VoiceService] 音频统计: 收到 ${this._audioChunksReceived} 帧, 发送STT ${this._framesSentToSTT} 帧`)
        }
      }, 5000)
    }
    return { ok: true, status: this._session.getStatus() }
  }

  disconnect() {
    this.stopListening()
    this.stopSpeaking()
    if (this._audioReceiver) { this._audioReceiver.stop(); this._audioReceiver = null }
    this._unsubscribeFromSession()
    this._session.releaseAudio(this._listeningAudioOwner)
    this._session.releaseAudio(this._ttsAudioOwner)
    this._session.release(this._sessionOwner)
    this._device = null
    this._connectionContext = null
    if (this._statsTimer) {
      clearInterval(this._statsTimer)
      this._statsTimer = null
    }
  }

  get isConnected() {
    return this._session.getStatus().control === 'connected'
  }

  get isAudioConnected() { return this._session.getStatus().audio === 'connected' }
  get isAudioFresh() { return this._session.getStatus().freshness.audio.fresh }
  get connectionStatus() { return this._session.getStatus() }

  onRecognized(cb) { this._recognizedCb = cb }
  onSubmit(cb) { this._submitCb = cb }
  onStopped(cb) { this._stoppedCb = cb }

  _subscribeToSession() {
    this._unsubscribeFromSession()
    this._sessionUnsubscribers = [
      this._session.on('audioChunk', (arrayBuffer) => {
        this._audioChunksReceived++
        if (this._audioChunksReceived <= 3) {
          console.log(`[VoiceService] 收到音频帧 #${this._audioChunksReceived}: ${arrayBuffer.byteLength} bytes`)
        }
        if (this._streamingEnabled && this._isListening && this._streamingClient) {
          this._streamingClient.pushPCM(arrayBuffer)
        } else if (this._audioReceiver) this._audioReceiver.feed(arrayBuffer)
      }),
      this._session.on('status', (status) => {
        this._device = status.device || null
        if (
          this._isListening
          && (status.audio !== 'connected' || !status.freshness.audio.fresh)
        ) {
          console.warn('[VoiceService] Rock5A 音频链路不可用，停止当前监听')
          this.stopListening()
        }
      }),
      this._session.on('ttsAck', (ack) => {
        if (!ack || ack.request_id !== this._pendingTtsRequestId) return
        if (ack.status === 'error' || ack.status === 'rejected') {
          console.warn('[VoiceService] Rock5A 拒绝 TTS 音频:', ack.reason || ack.status)
          this.stopSpeaking()
        }
      }),
    ]
  }

  _unsubscribeFromSession() {
    for (const unsubscribe of this._sessionUnsubscribers) unsubscribe()
    this._sessionUnsubscribers = []
  }

  get isVoiceOwner() { return this._voiceOwner }

  async startListening() {
    if (!this._voiceOwner) return { ok: false, reason: 'not_voice_owner' }
    if (this._queuedTTS && this._isSpeaking) this.beginSpeechTurn()
    if (this._halfDuplex && this._isSpeaking) return { ok: false, reason: 'tts_playing' }
    if (this._streamingEnabled) return await this._startStreamingListening()
    if (process.env.VUE_APP_ENABLE_XFYUN_CLOUD_ASR !== 'true') {
      return { ok: false, reason: 'cloud_asr_disabled' }
    }
    if (this._localSpeech) return { ok: false, reason: 'local_file_input_only' }
    if (this._isListening) return { ok: true, alreadyListening: true }
    if (this._listeningStartPromise) return await this._listeningStartPromise
    if (!this._device || !this._audioReceiver) {
      console.warn('[VoiceService] Rock5A 未连接，请先连接终端')
      return { ok: false, reason: 'rock5a_not_connected' }
    }
    if (!asrSignEndpoint(ASR_SESSION_PATH)) {
      console.error('[VoiceService] ASR sign server URL is not configured')
      return { ok: false, reason: 'gateway_not_configured' }
    }

    const token = ++this._listeningStartToken
    this._listeningStartPromise = this._startListeningInternal(token)
    try {
      return await this._listeningStartPromise
    } finally {
      if (token === this._listeningStartToken) this._listeningStartPromise = null
    }
  }

  async _startListeningInternal(token) {
    if (!this._session.requestAudio(this._listeningAudioOwner)) {
      return { ok: false, reason: 'audio_request_rejected' }
    }

    const audioReady = await this._session.waitForChannel('audio', {
      fresh: true,
      timeoutMs: 5000,
    })
    if (!audioReady.ok || token !== this._listeningStartToken) {
      // stopListening() 已释放旧令牌的 owner；这里再次释放会误伤随后启动的新一轮监听。
      if (token === this._listeningStartToken) {
        this._session.releaseAudio(this._listeningAudioOwner)
      }
      return {
        ok: false,
        reason: token !== this._listeningStartToken ? 'cancelled' : 'audio_unavailable',
        status: audioReady.status,
      }
    }

    this._framesSentToSTT = 0
    this._partialText = ''
    this._audioReceiver.start()
    console.log('[VoiceService] 音频链路就绪，连接讯飞 STT...')

    let socket
    try {
      socket = new WebSocket(await this._getWsUrl())
    } catch (error) {
      this._audioReceiver.stop()
      this._session.releaseAudio(this._listeningAudioOwner)
      return { ok: false, reason: 'stt_socket_create_failed', error }
    }
    this._xfWebSocket = socket

    return await new Promise((resolve) => {
      let settled = false
      const settle = (result) => {
        if (settled) return
        settled = true
        clearTimeout(openTimer)
        resolve(result)
      }
      const openTimer = setTimeout(() => {
        if (token !== this._listeningStartToken) {
          settle({ ok: false, reason: 'cancelled' })
          return
        }
        if (this._xfWebSocket === socket) {
          try { socket.close() } catch (_) {}
          this._xfWebSocket = null
        }
        this._audioReceiver.stop()
        this._session.releaseAudio(this._listeningAudioOwner)
        settle({ ok: false, reason: 'stt_connect_timeout' })
      }, 8000)

      socket.onopen = () => {
        if (token !== this._listeningStartToken || this._xfWebSocket !== socket) {
          try { socket.close() } catch (_) {}
          settle({ ok: false, reason: 'cancelled' })
          return
        }
        this._isListening = true
        console.log('[VoiceService] 讯飞 STT 已连接，开始发送音频帧')
        this._sendFirstFrame()
        this._audioReceiver.onFrameReady((base64Pcm) => {
          if (this._xfWebSocket === socket && socket.readyState === WebSocket.OPEN && this._isListening) {
            this._framesSentToSTT++
            socket.send(JSON.stringify({
              data: { status: 1, format: 'audio/L16;rate=16000', encoding: 'raw', audio: base64Pcm }
            }))
          }
        })
        settle({ ok: true, status: this._session.getStatus() })
      }

      socket.onmessage = (e) => this._handleXFResult(e.data)
      socket.onerror = (e) => {
        console.error('[VoiceService] 讯飞 STT 错误:', e)
        const opened = this._isListening
        if (this._xfWebSocket === socket) this.stopListening()
        if (!opened) settle({ ok: false, reason: 'stt_connect_error' })
      }
      socket.onclose = (e) => {
        console.log(`[VoiceService] 讯飞 STT 连接关闭 (code=${e.code}, reason=${e.reason})`)
        const opened = this._isListening
        if (this._xfWebSocket === socket) this.stopListening()
        if (!opened) settle({ ok: false, reason: 'stt_closed_before_ready' })
      }
    })
  }

  onStreamingEvent(callback) { this._streamingEventCb = callback }

  get queuedTTS() { return this._queuedTTS }

  setQueuedTTS(enabled) {
    this.stopSpeaking()
    this._queuedTTS = enabled === true
  }

  beginSpeechTurn() {
    this.stopSpeaking()
    this._speechSuppressed = false
  }

  cancelSpeechTurn() {
    this._speechSuppressed = true
    this.stopSpeaking()
  }

  setStreamingSpeech(enabled) {
    this.stopListening()
    this._streamingEnabled = enabled === true
  }

  _newStreamingClient() {
    if (this._streamingClient) this._streamingClient.cancel()
    const scheme = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const client = new StreamingAsrClient({ url: `${scheme}//${window.location.host}/ws/asr`,
      onPartial: text => { if (!this._bargeOnly && this._recognizedCb) this._recognizedCb(text) },
      onFinal: (text, event) => {
        // During board speech, consume only explicit interruption controls.
        // Ordinary echo and partials must never enter business execution.
        if (this._bargeOnly) {
          if (!/^(取消|停止|停一下)[。！？!?\s]*$/.test(text.trim())) return
          this.cancelSpeechTurn()
        }
        if (this._submitCb) this._submitCb(text, { requestId: event.requestId,
          idempotencyKey: event.requestId, source: { streamSessionId: event.sessionId,
            utteranceId: event.payload.utteranceId, sequence: event.payload.sequence } })
      },
      onEvent: event => { if (this._streamingEventCb) this._streamingEventCb(event) },
    })
    this._streamingClient = client
    return client
  }

  async _startStreamingListening() {
    if (this._isListening) return { ok: true, alreadyListening: true }
    if (!this._device) return { ok: false, reason: 'rock5a_not_connected' }
    const token = ++this._listeningStartToken
    if (!this._session.requestAudio(this._listeningAudioOwner)) return { ok: false, reason: 'audio_request_rejected' }
    try {
      const ready = await this._session.waitForChannel('audio', { fresh: true, timeoutMs: 5000 })
      if (!ready.ok || token !== this._listeningStartToken) throw new Error('audio_unavailable_or_cancelled')
      await this._newStreamingClient().start(16000)
      if (token !== this._listeningStartToken) { this._streamingClient.cancel(); return { ok: false, reason: 'cancelled' } }
      this._isListening = true
      return { ok: true, streaming: true }
    } catch (error) {
      if (token === this._listeningStartToken) this.stopListening()
      return { ok: false, reason: error.message }
    }
  }

  async _streamFile(file) {
    this.stopListening()
    if (this._halfDuplex) this.stopSpeaking()
    const token = this._streamFileToken
    const AC = window.AudioContext || window.webkitAudioContext
    const decoder = new AC()
    let decoded
    try { decoded = await decoder.decodeAudioData(await file.arrayBuffer()) }
    finally { await decoder.close() }
    if (token !== this._streamFileToken) return null
    const client = this._newStreamingClient()
    await client.start(decoded.sampleRate)
    const started = performance.now()
    const size = Math.round(decoded.sampleRate * 0.08)
    try {
      for (let offset = 0; offset < decoded.length; offset += size) {
        await new Promise(resolve => setTimeout(resolve, Math.max(0, started + offset / decoded.sampleRate * 1000 - performance.now())))
        if (token !== this._streamFileToken) return null
        const pcm = new Int16Array(Math.min(size, decoded.length - offset))
        for (let i = 0; i < pcm.length; i++) {
          let value = 0
          for (let ch = 0; ch < decoded.numberOfChannels; ch++) value += decoded.getChannelData(ch)[offset + i] / decoded.numberOfChannels
          pcm[i] = Math.max(-32768, Math.min(32767, Math.round(value * 32767)))
        }
        if (!client.pushPCM(pcm)) throw new Error('streaming_asr_disconnected')
      }
      const text = await client.finish()
      return token === this._streamFileToken ? { text, mock: false, streaming: true } : null
    } finally { client.cancel() }
  }

  setLocalSpeech(enabled) {
    this.stopListening()
    this.stopSpeaking()
    this._localSpeech = enabled === true
    // Web Audio BufferSource.stop can cancel an already queued reply.
    // Legacy device PCM queues have no per-request cancellation contract.
    this._useRock5aTTS = !this._localSpeech
  }

  async transcribeFile(file) {
    if (this._streamingEnabled) return await this._streamFile(file)
    if (!this._localSpeech) throw new Error('local_speech_disabled')
    this.stopListening()
    if (this._halfDuplex) this.stopSpeaking()
    const token = this._fileAsrToken
    const abort = new AbortController()
    this._fileAsrAbort = abort
    try {
      const response = await fetch('/api/local-speech/transcriptions', {
        method: 'POST', headers: { 'Content-Type': 'audio/wav' }, body: file,
        signal: abort.signal,
      })
      if (!response.ok) throw new Error(`Local ASR ${response.status}`)
      const result = await response.json()
      if (token !== this._fileAsrToken) return null
      if (result.mock !== false) throw new Error('local_asr_not_real')
      if (result.text) {
        if (this._recognizedCb) this._recognizedCb(result.text)
        if (this._submitCb) this._submitCb(result.text)
      }
      return result
    } finally {
      if (this._fileAsrAbort === abort) this._fileAsrAbort = null
    }
  }

  stopListening() {
    this._streamFileToken++
    if (this._streamingClient) this._streamingClient.cancel()
    this._fileAsrToken++
    if (this._fileAsrAbort) { this._fileAsrAbort.abort(); this._fileAsrAbort = null }
    this._listeningStartToken++
    this._listeningStartPromise = null
    const wasListening = this._isListening
    this._isListening = false
    if (this._audioReceiver) this._audioReceiver.stop()
    const socket = this._xfWebSocket
    this._xfWebSocket = null
    if (socket && socket.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({
        data: { status: 2, format: 'audio/L16;rate=16000', audio: '', encoding: 'raw' }
      }))
      socket.onclose = null
      socket.onerror = null
      socket.close()
    } else if (socket) {
      socket.onclose = null
      socket.onerror = null
      try { socket.close() } catch (_) {}
    }
    this._session.releaseAudio(this._listeningAudioOwner)
    // 通知 SmartOrb 同步 isListening 状态（STT 自动关闭时 critical）
    if (wasListening && this._stoppedCb) {
      try { this._stoppedCb() } catch (e) { console.warn('[VoiceService] _stoppedCb error:', e) }
    }
  }

  get isListening() { return this._isListening }

  async _getWsUrl() {
    if (process.env.VUE_APP_ENABLE_XFYUN_CLOUD_ASR !== 'true') {
      throw new Error('讯飞云端识别默认关闭；请启用本地流式识别。需要云端识别时须显式开启构建开关。')
    }
    const response = await fetch(asrSignEndpoint(ASR_SESSION_PATH), {
      method: 'POST',
    })
    if (!response.ok) throw new Error(`ASR session ${response.status}`)
    const session = await response.json()
    const signedUrl = new URL(session.url)
    if (
      signedUrl.protocol !== 'wss:'
      || signedUrl.hostname !== 'iat-api.xfyun.cn'
      || signedUrl.pathname !== '/v2/iat'
    ) {
      throw new Error('ASR session returned a forbidden endpoint')
    }
    this._asrAppId = String(session.appId || '')
    if (!this._asrAppId) throw new Error('ASR session missing appId')
    return signedUrl.toString()
  }

  _sendFirstFrame() {
    const p = {
      common: { app_id: this._asrAppId },
      business: { language: 'zh_cn', domain: 'iat', accent: 'mandarin', vad_eos: 3000, dwa: 'wpgs' },
      data: { status: 0, format: 'audio/L16;rate=16000', encoding: 'raw', audio: '' }
    }
    if (this._xfWebSocket && this._xfWebSocket.readyState === WebSocket.OPEN) {
      this._xfWebSocket.send(JSON.stringify(p))
    }
  }

  _handleXFResult(res) {
    let d
    try {
      d = JSON.parse(res)
    } catch (_) {
      console.warn('[VoiceService] 忽略无法解析的讯飞 STT 消息')
      return
    }
    if (d.code !== 0) {
      console.warn('[VoiceService] 讯飞 STT 返回错误:', d.code, d.message || '')
      return
    }
    if (d.data && d.data.result) {
      let s = '', w = d.data.result.ws
      for (let i = 0; i < w.length; i++) s += w[i].cw[0].w
      if (d.data.result.pgs === 'rpl') this._partialText = ''
      this._partialText = (this._partialText || '') + s
      if (this._recognizedCb) this._recognizedCb(this._partialText)
      if (d.data.status === 2) {
        this.stopListening()
        if (this._submitCb && this._partialText) this._submitCb(this._partialText)
        this._partialText = ''
      }
    }
  }

  get isSpeaking() { return this._isSpeaking }

  async speak(text, options = {}) {
    // Display-only pages never play; null (not false) so callers do not report a playback failure.
    if (!this._voiceOwner) return null
    if (this._speechSuppressed) return true
    text = speechSummary(text, options.speech)
    if (this._halfDuplex && !this._queuedTTS) this.stopListening()
    if (!text) return false
    this.stopSpeaking()
    const token = this._speakingToken
    this._isSpeaking = true
    const abortController = new AbortController()
    this._ttsAbortController = abortController
    console.log(`[VoiceService] speak() 开始 TTS: "${text.substring(0, 50)}..."`)

    try {
      if (this._queuedTTS) return await this._speakQueued(text, token, abortController)
      const response = await fetch(this._localSpeech ? '/api/local-speech/speech' : ttsEndpoint(TTS_API_PATH), {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json'
        },
        body: JSON.stringify({
          model: TTS_MODEL,
          input: text,
          voice: TTS_VOICE,
          sample_rate: 32000,
        }),
        signal: abortController.signal
      })

      if (token !== this._speakingToken) return false

      if (!response.ok) {
        const errText = await response.text().catch(() => '')
        console.error(`[VoiceService] TTS API ${response.status}:`, errText.substring(0, 200))
        this._isSpeaking = false
        return false
      }

      const arrayBuffer = await response.arrayBuffer()
      if (token !== this._speakingToken) return false

      // 优先按需打开 Rock5A 音频通道，不依赖控制通道伪在线状态。
      if (this._useRock5aTTS && this._device) {
        console.log('[VoiceService] 使用 Rock5A 播放 TTS')
        const sent = await this._sendTTSViaRock5a(arrayBuffer, token)
        if (sent) return true
      }

      if (token !== this._speakingToken) return false
      console.log('[VoiceService] Rock5A 播放不可用，降级到本地播放')
      return await this._playLocally(arrayBuffer, token)
    } catch (err) {
      if (err.name !== 'AbortError' && token === this._speakingToken) {
        this._isSpeaking = false
        console.error('[VoiceService] TTS 失败:', err)
      }
      return false
    }
  }

  stopSpeaking() {
    const stopQueued = this._queuedTTS && this._isSpeaking
    const wasBargeOnly = this._bargeOnly
    this._bargeOnly = false
    this._speakingToken++
    if (this._ttsAbortController) { this._ttsAbortController.abort(); this._ttsAbortController = null }
    if (this._ttsSource) { try { this._ttsSource.stop() } catch(e) {} this._ttsSource = null }
    if (this._ttsAudioReleaseTimer) {
      clearTimeout(this._ttsAudioReleaseTimer)
      this._ttsAudioReleaseTimer = null
    }
    this._pendingTtsRequestId = null
    this._session.releaseAudio(this._ttsAudioOwner)
    this._isSpeaking = false
    if (wasBargeOnly) this.stopListening() // Drop buffered echo and late ASR results.
    if (stopQueued) {
      const sequence = ++this._queuedSequence
      fetch('/api/local-speech/playback/cancel', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ owner: this._queuedOwner, sequence }), keepalive: true,
      }).catch(() => {})
    }
  }

  async _speakQueued(text, token, abortController) {
    const sequence = ++this._queuedSequence
    const timer = setTimeout(() => abortController.abort(), 45000)
    const current = () => token === this._speakingToken
    let finished = false
    this._bargeOnly = this._streamingEnabled
    if (!this._streamingEnabled) this.stopListening()
    try {
      const response = await fetch('/api/local-speech/playback', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ input: text, owner: this._queuedOwner, sequence }),
        signal: abortController.signal,
      })
      if (!response.ok) throw new Error(`board_tts_${response.status}`)
      const job = await response.json()
      if (!current()) return false
      if (this._bargeOnly && this._device) {
        this._startStreamingListening().catch(() => {})
      }
      while (current()) {
        const statusResponse = await fetch(`/api/local-speech/playback/${encodeURIComponent(job.request_id)}?owner=${encodeURIComponent(this._queuedOwner)}`, {
          signal: abortController.signal,
        })
        if (!statusResponse.ok) throw new Error('board_tts_status_failed')
        const status = await statusResponse.json()
        if (!current()) return false
        if (status.state === 'completed') { finished = true; return true }
        if (status.state === 'cancelled') { finished = true; return false }
        if (status.state === 'error') throw new Error(status.error || 'board_tts_failed')
        await new Promise(resolve => setTimeout(resolve, 60))
      }
      return false
    } finally {
      clearTimeout(timer)
      if (current()) {
        // A deadline/error must cancel physical playback as well as HTTP polling.
        if (!finished) this.stopSpeaking()
        else {
          this._isSpeaking = false
          if (this._bargeOnly) this.stopListening()
          this._bargeOnly = false
        }
      }
    }
  }

  /**
   * 通过 Rock5A 播放 TTS 音频
   */
  async _sendTTSViaRock5a(arrayBuffer, speakingToken = null) {
    const isCurrent = () => speakingToken === null || speakingToken === this._speakingToken
    if (!isCurrent()) return false
    if (!this._session.requestAudio(this._ttsAudioOwner)) return false

    try {
      const audioReadyPromise = this._session.waitForChannel('audio', {
        fresh: false,
        timeoutMs: 5000,
      })
      // decodeAudioData 会自动重采样到 AudioContext 的 sampleRate
      const AC = window.AudioContext || window.webkitAudioContext
      const ctx = new AC()  // 使用默认采样率，让浏览器自行处理
      const audioBuffer = await ctx.decodeAudioData(arrayBuffer)
      const audioReady = await audioReadyPromise
      if (!audioReady.ok || !isCurrent()) {
        await ctx.close()
        if (isCurrent()) this._session.releaseAudio(this._ttsAudioOwner)
        return false
      }

      // 提取 PCM 数据（16bit），重采样到 16kHz 发送给 Rock5A
      const targetSr = 16000
      const sourceSr = audioBuffer.sampleRate
      const sourceData = audioBuffer.getChannelData(0)
      // 线性重采样到 16kHz，减少语音在 Rock5A 扬声器上的高频毛刺。
      const ratio = sourceSr / targetSr
      const targetLen = Math.floor(sourceData.length / ratio)
      const pcm = new Int16Array(targetLen)
      for (let i = 0; i < targetLen; i++) {
        const sourcePosition = i * ratio
        const sourceIndex = Math.floor(sourcePosition)
        const nextIndex = Math.min(sourceIndex + 1, sourceData.length - 1)
        const fraction = sourcePosition - sourceIndex
        const interpolated = sourceData[sourceIndex] * (1 - fraction)
          + sourceData[nextIndex] * fraction
        const s = Math.max(-1, Math.min(1, interpolated))
        pcm[i] = s < 0 ? s * 0x8000 : s * 0x7FFF
      }

      if (!isCurrent()) {
        await ctx.close()
        return false
      }

      // 通过 WS 发送 PCM 数据到 Rock5A
      console.log(`[VoiceService] 发送 TTS 到 Rock5A: ${pcm.length} samples (${(targetLen/targetSr).toFixed(1)}s)`)
      const requestId = `tts-${Date.now()}-${Math.random().toString(16).slice(2)}`
      this._pendingTtsRequestId = requestId
      const metadataSent = this._session.sendAudio(JSON.stringify({
        type: 'tts_meta',
        request_id: requestId,
        sample_rate: targetSr,
        channels: 1,
        sample_format: 's16le',
        byte_length: pcm.byteLength,
      }))
      if (!metadataSent || !this._session.sendAudio(pcm.buffer)) {
        this._pendingTtsRequestId = null
        await ctx.close()
        this._session.releaseAudio(this._ttsAudioOwner)
        return false
      }

      // 等待播放完成
      const duration = (pcm.length / targetSr) * 1000
      this._ttsAudioReleaseTimer = setTimeout(() => {
        if (!isCurrent()) return
        this._isSpeaking = false
        this._ttsAudioReleaseTimer = null
        this._pendingTtsRequestId = null
        this._session.releaseAudio(this._ttsAudioOwner)
      }, duration + 200)

      await ctx.close()
      return true
    } catch (err) {
      if (isCurrent()) {
        this._session.releaseAudio(this._ttsAudioOwner)
        console.error('[VoiceService] Rock5A TTS 发送失败:', err)
      }
      return false
    }
  }

  /**
   * 本地播放 TTS 音频（PC扬声器）
   */
  async _playLocally(arrayBuffer, speakingToken = null) {
    const isCurrent = () => speakingToken === null || speakingToken === this._speakingToken
    if (!isCurrent()) return false
    const AC = window.AudioContext || window.webkitAudioContext
    if (!this._ttsAudioCtx) { this._ttsAudioCtx = new AC({ sampleRate: 16000 }) }
    if (this._ttsAudioCtx.state === 'suspended') {
      await this._ttsAudioCtx.resume()
    }
    const audioBuffer = await this._ttsAudioCtx.decodeAudioData(arrayBuffer)
    if (!isCurrent()) return false
    if (this._ttsAudioCtx.state !== 'running') {
      this._isSpeaking = false
      return false
    }
    this._playAudioBuffer(audioBuffer, speakingToken)
    return true
  }

  _playAudioBuffer(buffer, speakingToken = null) {
    if (!this._ttsAudioCtx) return
    if (this._ttsSource) { try { this._ttsSource.stop() } catch(e) {} }
    const source = this._ttsAudioCtx.createBufferSource()
    source.buffer = buffer
    source.connect(this._ttsAudioCtx.destination)
    source.onended = () => {
      const isCurrent = speakingToken === null || speakingToken === this._speakingToken
      if (this._ttsSource !== source || !isCurrent) return
      this._isSpeaking = false
      this._ttsSource = null
    }
    source.start(0)
    this._ttsSource = source
  }

  onCommand(cb) { this._commandCb = cb }

  execute(text) {
    if (!text) return
    if (this._executeCb) {
      this._executeCb(text)
    }
  }

  onExecute(cb) { this._executeCb = cb }
}
