/**
 * rock5a_audio.js — Rock5a 麦克风音频接收器
 *
 * 接收来自 Rock5a reSpeaker 的原始 PCM 音频流（16kHz, int16, mono），
 * 将 int16 PCM 数据转为 base64，送入讯飞 STT WebSocket 进行语音识别。
 *
 * 替代原有的 getUserMedia → ScriptProcessor → Xunfei 流程。
 */

/**
 * 将 Int16Array PCM 数据转换为 base64 字符串
 * @param {Int16Array} int16Array
 * @returns {string} base64 encoded string
 */
function int16ToBase64(int16Array) {
  const bytes = new Uint8Array(int16Array.buffer, int16Array.byteOffset, int16Array.byteLength)
  let binary = ''
  for (let i = 0; i < bytes.byteLength; i++) {
    binary += String.fromCharCode(bytes[i])
  }
  return btoa(binary)
}

/**
 * Rock5a 音频接收器
 *
 * 接收来自 Rock5aConnection 的音频 ArrayBuffer 块，
 * 累积后转换格式并通过回调输出，供 STT 流程使用。
 */
// start() 到 onFrameReady() 真正注册之间（等讯飞 WS 握手完成）这段窗口
// 期产出的帧不能被丢弃：以前是直接丢弃，导致用户刚开口说的头几个字
// 系统性地被吐掉，跟"要很大声/说很久才能识别"的症状高度吻合。这里
// 缓存这段窗口期的帧，回调一注册就立刻按顺序补发出去。设置上限避免
// 握手异常慢或一直不 open 时无限堆积。
const PENDING_FRAMES_LIMIT = 50 // 50 * 80ms ≈ 4s，足够覆盖正常握手延迟

// 更早一层的同类问题：voiceService.startListening() 里，请求 Rock5A
// 音频 WS（8771）连接、等 waitForChannel({fresh:true}) 确认真的有新鲜
// 音频在流动，这两步都发生在 _audioReceiver.start() 之前——但 Rock5A
// 那边只要 WS 一 onopen 就持续推流，不会等浏览器"准备好"。这段窗口期
// 产出的 chunk 之前会被 feed() 里的 _isActive===false 直接丢弃。
// 缓存原始 chunk，start() 时回放进正常流程即可自然衔接上面的帧级缓存。
const PENDING_RAW_CHUNKS_LIMIT = 100

export class Rock5aAudioReceiver {
  constructor() {
    this._buffer = new Int16Array(0)
    this._onFrameReady = null          // fn(base64Pcm) — 每攒够一帧触发
    this._isActive = false
    this._pendingFrames = []           // 回调注册前产出的帧，先攒着
    this._pendingRawChunks = []        // start() 之前到达的原始 arrayBuffer，先攒着
  }

  get isActive() {
    return this._isActive
  }

  /**
   * 注册帧就绪回调。注册时会立即补发缓存的“握手等待期”帧，
   * 保证说话开头不会因为回调还没就绪而被吞掉。
   * @param {Function} fn - fn(base64String) 接收 base64 编码的 PCM 数据
   */
  onFrameReady(fn) {
    this._onFrameReady = fn
    if (fn && this._pendingFrames.length) {
      const pending = this._pendingFrames
      this._pendingFrames = []
      pending.forEach(fn)
    }
  }

  /**
   * 开始接收。会先把 start() 调用前已到达的原始音频块（音频 WS 已连接、
   * 但监听会话还没真正开始那段窗口期）回放一遍，避免丢失说话开头。
   */
  start() {
    this._isActive = true
    this._buffer = new Int16Array(0)
    this._pendingFrames = []
    if (this._pendingRawChunks.length) {
      const raw = this._pendingRawChunks
      this._pendingRawChunks = []
      raw.forEach((chunk) => this.feed(chunk))
    }
  }

  /**
   * 停止接收
   */
  stop() {
    this._isActive = false
    this._buffer = new Int16Array(0)
    this._pendingFrames = []
    this._pendingRawChunks = []
  }

  /**
   * 处理来自 WebSocket 的原始二进制音频数据
   * Rock5a 每次发送 4096 samples (8192 bytes) 的 int16 PCM
   *
   * @param {ArrayBuffer} arrayBuffer — Rock5a WebSocket 二进制帧
   */
  feed(arrayBuffer) {
    if (!this._isActive) {
      // 监听会话还没真正开始（start() 还没调用）：先攒住原始块，
      // start() 时会回放，不再像以前那样直接丢弃。
      this._pendingRawChunks.push(arrayBuffer)
      if (this._pendingRawChunks.length > PENDING_RAW_CHUNKS_LIMIT) {
        this._pendingRawChunks.shift()
      }
      return
    }

    const incoming = new Int16Array(arrayBuffer)

    // 追加到累积缓冲
    let combined = new Int16Array(this._buffer.length + incoming.length)
    combined.set(this._buffer, 0)
    combined.set(incoming, this._buffer.length)

    // 每 1280 samples (80ms at 16kHz, Xunfei 推荐帧大小) 发送一次
    const FRAME_SAMPLES = 1280
    while (combined.length >= FRAME_SAMPLES) {
      const frame = combined.slice(0, FRAME_SAMPLES)
      const base64 = int16ToBase64(frame)

      if (this._onFrameReady) {
        this._onFrameReady(base64)
      } else {
        // 讯飞 WS 握手还没完成、回调尚未注册：先攒着，onFrameReady()
        // 注册时会按顺序补发，而不是像以前那样直接丢弃说话开头的内容。
        this._pendingFrames.push(base64)
        if (this._pendingFrames.length > PENDING_FRAMES_LIMIT) {
          this._pendingFrames.shift()
        }
      }

      // 保留剩余部分
      const remaining = new Int16Array(combined.length - FRAME_SAMPLES)
      remaining.set(combined.slice(FRAME_SAMPLES))
      combined = remaining
    }

    this._buffer = combined
  }

  /**
   * 清空缓冲，将剩余数据作为最后一帧发送
   */
  flush() {
    if (this._buffer.length > 0 && this._isActive) {
      const base64 = int16ToBase64(this._buffer)
      if (this._onFrameReady) {
        this._onFrameReady(base64)
      }
    }
    this._buffer = new Int16Array(0)
  }
}

export default Rock5aAudioReceiver
