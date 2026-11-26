/**
 * CloudIntentService.js
 * M06/M09: LLM 对话服务 + 云端意图解析
 * 多轮上下文管理、流式输出、错误重试
 */

const ANTHROPIC_API_URL = 'https://api.anthropic.com/v1/messages'
const DEFAULT_MODEL = 'claude-sonnet-4-6'
const MAX_RETRIES = 3
const RETRY_DELAY_MS = 1000

/**
 * 对话上下文管理
 */
class ConversationContext {
  constructor(maxTurns = 10) {
    this.maxTurns = maxTurns
    this.messages = []
    this.systemPrompt = `你是一个智能语音助手，负责理解用户的多模态输入（语音、手势、表情）并给出准确的意图解析和自然的回应。
请以JSON格式返回意图解析结果，包含以下字段：
- intent: 用户意图类别（如 query、command、chitchat、navigation 等）
- entities: 提取的实体信息
- confidence: 置信度 0-1
- response: 对用户的自然语言回应
- actions: 需要执行的动作列表`
  }

  addUserMessage(content) {
    this.messages.push({ role: 'user', content })
    this._trimHistory()
  }

  addAssistantMessage(content) {
    this.messages.push({ role: 'assistant', content })
    this._trimHistory()
  }

  _trimHistory() {
    if (this.messages.length > this.maxTurns * 2) {
      // 保留前2条（初始上下文）和最新的 maxTurns*2-2 条
      this.messages = [
        ...this.messages.slice(0, 2),
        ...this.messages.slice(-(this.maxTurns * 2 - 2))
      ]
    }
  }

  getMessages() {
    return [...this.messages]
  }

  clear() {
    this.messages = []
  }
}

/**
 * 流式响应解析器
 */
class StreamParser {
  constructor(onChunk, onComplete, onError) {
    this.onChunk = onChunk
    this.onComplete = onComplete
    this.onError = onError
    this.buffer = ''
    this.fullText = ''
  }

  async processStream(response) {
    const reader = response.body.getReader()
    const decoder = new TextDecoder()

    try {
      while (true) {
        const { done, value } = await reader.read()
        if (done) break

        this.buffer += decoder.decode(value, { stream: true })
        this._parseBuffer()
      }
      this.onComplete(this.fullText)
    } catch (err) {
      this.onError(err)
    }
  }

  _parseBuffer() {
    const lines = this.buffer.split('\n')
    this.buffer = lines.pop() // 保留不完整的行

    for (const line of lines) {
      if (line.startsWith('data: ')) {
        const data = line.slice(6).trim()
        if (data === '[DONE]') continue
        try {
          const parsed = JSON.parse(data)
          const delta = parsed.delta?.text || ''
          if (delta) {
            this.fullText += delta
            this.onChunk(delta, this.fullText)
          }
        } catch {
          // 忽略解析错误
        }
      }
    }
  }
}

/**
 * CloudIntentService 主服务类
 */
class CloudIntentService {
  constructor(options = {}) {
    this.apiKey = options.apiKey || null
    this.model = options.model || DEFAULT_MODEL
    this.maxRetries = options.maxRetries || MAX_RETRIES
    this.context = new ConversationContext(options.maxContextTurns || 10)
    this.isStreaming = false
    this._abortController = null
    this._listeners = {}
  }

  /**
   * 事件监听
   */
  on(event, handler) {
    if (!this._listeners[event]) this._listeners[event] = []
    this._listeners[event].push(handler)
    return () => this.off(event, handler)
  }

  off(event, handler) {
    if (this._listeners[event]) {
      this._listeners[event] = this._listeners[event].filter(h => h !== handler)
    }
  }

  _emit(event, data) {
    ;(this._listeners[event] || []).forEach(h => h(data))
  }

  /**
   * 解析用户意图（非流式）
   */
  async parseIntent(userInput, multimodalContext = {}) {
    const enrichedInput = this._buildEnrichedInput(userInput, multimodalContext)
    this.context.addUserMessage(enrichedInput)

    let lastError
    for (let attempt = 0; attempt < this.maxRetries; attempt++) {
      try {
        const result = await this._callAPI(this.context.getMessages(), false)
        const parsed = this._parseResponse(result)
        this.context.addAssistantMessage(result)
        this._emit('intent', parsed)
        return parsed
      } catch (err) {
        lastError = err
        if (attempt < this.maxRetries - 1) {
          await this._delay(RETRY_DELAY_MS * (attempt + 1))
        }
      }
    }

    this._emit('error', lastError)
    throw lastError
  }

  /**
   * 流式对话
   */
  async streamChat(userInput, multimodalContext = {}, callbacks = {}) {
    const { onChunk, onComplete, onError } = callbacks
    const enrichedInput = this._buildEnrichedInput(userInput, multimodalContext)
    this.context.addUserMessage(enrichedInput)

    this.isStreaming = true
    this._abortController = new AbortController()

    let fullText = ''

    const parser = new StreamParser(
      (chunk, accumulated) => {
        fullText = accumulated
        onChunk && onChunk(chunk, accumulated)
        this._emit('chunk', { chunk, accumulated })
      },
      (text) => {
        this.isStreaming = false
        this.context.addAssistantMessage(text)
        const parsed = this._parseResponse(text)
        onComplete && onComplete(parsed)
        this._emit('complete', parsed)
      },
      (err) => {
        this.isStreaming = false
        onError && onError(err)
        this._emit('error', err)
      }
    )

    try {
      const response = await this._callAPI(
        this.context.getMessages(),
        true,
        this._abortController.signal
      )
      await parser.processStream(response)
    } catch (err) {
      if (err.name !== 'AbortError') {
        this.isStreaming = false
        onError && onError(err)
        this._emit('error', err)
      }
    }
  }

  /**
   * 中断流式输出
   */
  abortStream() {
    if (this._abortController) {
      this._abortController.abort()
      this.isStreaming = false
    }
  }

  /**
   * 构建包含多模态上下文的输入
   */
  _buildEnrichedInput(text, ctx) {
    if (!ctx || Object.keys(ctx).length === 0) return text

    const parts = [text]
    if (ctx.gesture) parts.push(`[手势: ${ctx.gesture}]`)
    if (ctx.emotion) parts.push(`[表情情绪: ${ctx.emotion}]`)
    if (ctx.eyeGaze) parts.push(`[视线方向: ${ctx.eyeGaze}]`)
    if (ctx.confidence != null) parts.push(`[语音置信度: ${ctx.confidence.toFixed(2)}]`)

    return parts.join(' ')
  }

  /**
   * 调用 Anthropic API
   */
  async _callAPI(messages, stream = false, signal = null) {
    const headers = {
      'Content-Type': 'application/json',
      'anthropic-version': '2023-06-01'
    }
    if (this.apiKey) headers['x-api-key'] = this.apiKey

    const body = {
      model: this.model,
      max_tokens: 1000,
      system: this.context.systemPrompt,
      messages,
      stream
    }

    const fetchOpts = { method: 'POST', headers, body: JSON.stringify(body) }
    if (signal) fetchOpts.signal = signal

    const response = await fetch(ANTHROPIC_API_URL, fetchOpts)

    if (!response.ok) {
      const errText = await response.text()
      throw new Error(`API Error ${response.status}: ${errText}`)
    }

    if (stream) return response

    const data = await response.json()
    return data.content?.map(b => b.text || '').join('') || ''
  }

  /**
   * 解析 LLM 返回的意图结构
   */
  _parseResponse(text) {
    // 尝试提取 JSON
    const jsonMatch = text.match(/\{[\s\S]*\}/)
    if (jsonMatch) {
      try {
        return JSON.parse(jsonMatch[0])
      } catch {
        // fall through
      }
    }
    // 降级：返回原始文本包装
    return {
      intent: 'chitchat',
      entities: {},
      confidence: 0.5,
      response: text,
      actions: []
    }
  }

  _delay(ms) {
    return new Promise(resolve => setTimeout(resolve, ms))
  }

  /**
   * 重置对话上下文
   */
  resetContext() {
    this.context.clear()
    this._emit('reset', null)
  }

  /**
   * 获取当前上下文长度
   */
  getContextLength() {
    return this.context.getMessages().length
  }
}

// 单例导出
let _instance = null

export function getCloudIntentService(options = {}) {
  if (!_instance) {
    _instance = new CloudIntentService(options)
  }
  return _instance
}

export default CloudIntentService
