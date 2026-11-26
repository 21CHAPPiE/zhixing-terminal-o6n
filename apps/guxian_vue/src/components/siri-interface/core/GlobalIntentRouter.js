/**
 * GlobalIntentRouter - 全局意图路由器
 * 手势意图映射 + 仲裁矩阵 + 双击确认
 */

// 意图类型定义
export const IntentTypes = {
  // 基础交互
  ACTIVATE: 'ACTIVATE',           // 激活助手
  DEACTIVATE: 'DEACTIVATE',       // 停用助手
  CONFIRM: 'CONFIRM',             // 确认操作
  CANCEL: 'CANCEL',               // 取消操作

  // 语音相关
  START_LISTENING: 'START_LISTENING',
  STOP_LISTENING: 'STOP_LISTENING',
  TOGGLE_LISTENING: 'TOGGLE_LISTENING',

  // 导航
  NAVIGATE_BACK: 'NAVIGATE_BACK',
  NAVIGATE_HOME: 'NAVIGATE_HOME',
  NAVIGATE_NEXT: 'NAVIGATE_NEXT',

  // 内容操作
  SCROLL_UP: 'SCROLL_UP',
  SCROLL_DOWN: 'SCROLL_DOWN',
  ZOOM_IN: 'ZOOM_IN',
  ZOOM_OUT: 'ZOOM_OUT',

  // 系统操作
  SETTINGS: 'SETTINGS',
  HELP: 'HELP',
  EMERGENCY: 'EMERGENCY',

  // 自定义
  CUSTOM: 'CUSTOM',
  UNKNOWN: 'UNKNOWN',
}

// 手势类型定义
export const GestureTypes = {
  TAP: 'tap',
  DOUBLE_TAP: 'double_tap',
  LONG_PRESS: 'long_press',
  SWIPE_LEFT: 'swipe_left',
  SWIPE_RIGHT: 'swipe_right',
  SWIPE_UP: 'swipe_up',
  SWIPE_DOWN: 'swipe_down',
  PINCH: 'pinch',
  SPREAD: 'spread',
  ROTATE: 'rotate',
  VOICE: 'voice',
  KEYBOARD: 'keyboard',
}

// 手势到意图的映射表
const GESTURE_INTENT_MAP = {
  [GestureTypes.TAP]: IntentTypes.TOGGLE_LISTENING,
  [GestureTypes.DOUBLE_TAP]: IntentTypes.CONFIRM,
  [GestureTypes.LONG_PRESS]: IntentTypes.ACTIVATE,
  [GestureTypes.SWIPE_LEFT]: IntentTypes.NAVIGATE_BACK,
  [GestureTypes.SWIPE_RIGHT]: IntentTypes.NAVIGATE_NEXT,
  [GestureTypes.SWIPE_UP]: IntentTypes.SCROLL_UP,
  [GestureTypes.SWIPE_DOWN]: IntentTypes.SCROLL_DOWN,
  [GestureTypes.PINCH]: IntentTypes.ZOOM_OUT,
  [GestureTypes.SPREAD]: IntentTypes.ZOOM_IN,
  [GestureTypes.VOICE]: IntentTypes.START_LISTENING,
  [GestureTypes.KEYBOARD]: IntentTypes.CUSTOM,
}

// 仲裁优先级矩阵 - 当多个意图冲突时，高优先级胜出
const ARBITRATION_PRIORITY = {
  [IntentTypes.EMERGENCY]: 100,
  [IntentTypes.CANCEL]: 90,
  [IntentTypes.DEACTIVATE]: 80,
  [IntentTypes.CONFIRM]: 70,
  [IntentTypes.ACTIVATE]: 60,
  [IntentTypes.STOP_LISTENING]: 55,
  [IntentTypes.START_LISTENING]: 50,
  [IntentTypes.TOGGLE_LISTENING]: 45,
  [IntentTypes.NAVIGATE_BACK]: 40,
  [IntentTypes.NAVIGATE_HOME]: 38,
  [IntentTypes.NAVIGATE_NEXT]: 35,
  [IntentTypes.SETTINGS]: 30,
  [IntentTypes.HELP]: 25,
  [IntentTypes.SCROLL_UP]: 20,
  [IntentTypes.SCROLL_DOWN]: 20,
  [IntentTypes.ZOOM_IN]: 15,
  [IntentTypes.ZOOM_OUT]: 15,
  [IntentTypes.CUSTOM]: 10,
  [IntentTypes.UNKNOWN]: 0,
}

// 需要双击确认的意图列表
const DOUBLE_CONFIRM_INTENTS = new Set([
  IntentTypes.DEACTIVATE,
  IntentTypes.EMERGENCY,
  IntentTypes.NAVIGATE_HOME,
])

// 意图互斥组 - 同组意图不能同时存在
const MUTEX_GROUPS = [
  [IntentTypes.START_LISTENING, IntentTypes.STOP_LISTENING],
  [IntentTypes.ZOOM_IN, IntentTypes.ZOOM_OUT],
  [IntentTypes.NAVIGATE_BACK, IntentTypes.NAVIGATE_NEXT],
  [IntentTypes.ACTIVATE, IntentTypes.DEACTIVATE],
]

export class GlobalIntentRouter {
  constructor(options = {}) {
    this.options = {
      doubleTapTimeout: 300,        // 双击超时(ms)
      doubleConfirmTimeout: 2000,   // 双击确认超时(ms)
      intentQueueSize: 10,          // 意图队列大小
      debugMode: false,
      ...options,
    }

    // 状态
    this._pendingIntents = []           // 待处理意图队列
    this._confirmedIntents = new Set()  // 已确认意图
    this._pendingConfirm = null         // 等待双击确认的意图
    this._lastTapTime = 0
    this._lastGesture = null

    // 处理器注册表
    this._handlers = new Map()          // intentType -> [handler]
    this._middlewares = []              // 中间件链
    this._filters = []                  // 过滤器列表

    // 统计
    this._stats = {
      totalRouted: 0,
      confirmed: 0,
      cancelled: 0,
      conflicts: 0,
    }

    // 绑定方法
    this._confirmTimer = null
  }

  /**
   * 注册意图处理器
   * @param {string} intentType - 意图类型
   * @param {Function} handler - 处理函数 (intent, context) => void
   * @param {Object} options - 选项 { priority, once }
   */
  on(intentType, handler, options = {}) {
    if (!this._handlers.has(intentType)) {
      this._handlers.set(intentType, [])
    }

    const entry = {
      handler,
      priority: options.priority || 0,
      once: options.once || false,
    }

    const handlers = this._handlers.get(intentType)
    handlers.push(entry)
    // 按优先级排序
    handlers.sort((a, b) => b.priority - a.priority)

    return () => this.off(intentType, handler)
  }

  /**
   * 注销意图处理器
   */
  off(intentType, handler) {
    if (!this._handlers.has(intentType)) return
    const handlers = this._handlers.get(intentType)
    const idx = handlers.findIndex(e => e.handler === handler)
    if (idx !== -1) handlers.splice(idx, 1)
  }

  /**
   * 添加中间件
   * @param {Function} middleware - (intent, next) => void
   */
  use(middleware) {
    this._middlewares.push(middleware)
    return this
  }

  /**
   * 添加过滤器
   * @param {Function} filter - (intent) => boolean，返回false则过滤掉
   */
  addFilter(filter) {
    this._filters.push(filter)
    return this
  }

  /**
   * 从手势映射意图
   * @param {string} gesture - 手势类型
   * @param {Object} context - 上下文信息
   * @returns {string} 意图类型
   */
  mapGestureToIntent(gesture, context = {}) {
    // 检查自定义映射
    if (context.customMap && context.customMap[gesture]) {
      return context.customMap[gesture]
    }

    // 使用默认映射
    return GESTURE_INTENT_MAP[gesture] || IntentTypes.UNKNOWN
  }

  /**
   * 路由手势 - 主入口
   * @param {string} gesture - 手势类型
   * @param {Object} context - 上下文
   */
  async routeGesture(gesture, context = {}) {
    const intentType = this.mapGestureToIntent(gesture, context)
    return this.routeIntent(intentType, { ...context, gesture, source: 'gesture' })
  }

  /**
   * 路由意图 - 核心路由逻辑
   * @param {string} intentType - 意图类型
   * @param {Object} context - 上下文
   */
  async routeIntent(intentType, context = {}) {
    const intent = this._createIntent(intentType, context)

    this._log('Routing intent:', intent)
    this._stats.totalRouted++

    // 1. 应用过滤器
    if (!this._applyFilters(intent)) {
      this._log('Intent filtered out:', intent.type)
      return null
    }

    // 2. 检查是否需要双击确认
    if (DOUBLE_CONFIRM_INTENTS.has(intentType)) {
      return this._handleDoubleConfirm(intent, context)
    }

    // 3. 仲裁
    const arbitrated = this._arbitrate([intent])
    if (!arbitrated) {
      this._log('Intent arbitrated out:', intent.type)
      this._stats.conflicts++
      return null
    }

    // 4. 中间件链
    return this._runMiddlewares(arbitrated, context)
  }

  /**
   * 路由多个意图（并发冲突场景）
   * @param {Array} intents - [{type, context}, ...]
   */
  async routeMultiple(intents) {
    const intentObjects = intents.map(({ type, context = {} }) =>
      this._createIntent(type, context)
    )

    // 过滤
    const filtered = intentObjects.filter(i => this._applyFilters(i))

    // 仲裁 - 选出最高优先级
    const winner = this._arbitrate(filtered)
    if (!winner) return null

    return this._runMiddlewares(winner, winner.context)
  }

  /**
   * 创建意图对象
   */
  _createIntent(type, context = {}) {
    return {
      id: `intent_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
      type,
      context,
      timestamp: Date.now(),
      priority: ARBITRATION_PRIORITY[type] ?? 0,
    }
  }

  /**
   * 应用所有过滤器
   */
  _applyFilters(intent) {
    return this._filters.every(filter => {
      try {
        return filter(intent)
      } catch (e) {
        console.error('[GlobalIntentRouter] Filter error:', e)
        return true // 过滤器出错时放行
      }
    })
  }

  /**
   * 仲裁矩阵 - 解决意图冲突
   * @param {Array} intents - 候选意图列表
   * @returns {Object|null} 胜出意图
   */
  _arbitrate(intents) {
    if (!intents.length) return null
    if (intents.length === 1) return intents[0]

    // 按优先级排序
    const sorted = [...intents].sort((a, b) => b.priority - a.priority)
    const winner = sorted[0]

    // 检查互斥组
    for (const group of MUTEX_GROUPS) {
      const inGroup = sorted.filter(i => group.includes(i.type))
      if (inGroup.length > 1) {
        // 互斥冲突，只保留最高优先级
        this._log('Mutex conflict resolved:', inGroup.map(i => i.type))
      }
    }

    return winner
  }

  /**
   * 双击确认逻辑
   */
  async _handleDoubleConfirm(intent, context) {
    if (this._pendingConfirm && this._pendingConfirm.type === intent.type) {
      // 第二次点击 - 确认
      clearTimeout(this._confirmTimer)
      this._pendingConfirm = null
      this._stats.confirmed++
      this._log('Double confirm accepted:', intent.type)
      return this._runMiddlewares(intent, context)
    }

    // 第一次点击 - 等待确认
    this._pendingConfirm = intent
    this._log('Waiting for double confirm:', intent.type)

    // 触发等待确认事件
    this._dispatch('PENDING_CONFIRM', intent)

    return new Promise((resolve) => {
      this._confirmTimer = setTimeout(() => {
        this._pendingConfirm = null
        this._stats.cancelled++
        this._log('Double confirm timed out:', intent.type)
        this._dispatch('CONFIRM_TIMEOUT', intent)
        resolve(null)
      }, this.options.doubleConfirmTimeout)
    })
  }

  /**
   * 取消待确认意图
   */
  cancelPendingConfirm() {
    if (this._pendingConfirm) {
      clearTimeout(this._confirmTimer)
      const cancelled = this._pendingConfirm
      this._pendingConfirm = null
      this._stats.cancelled++
      this._dispatch('CONFIRM_CANCELLED', cancelled)
    }
  }

  /**
   * 运行中间件链并分发到处理器
   */
  async _runMiddlewares(intent, context) {
    let index = 0

    const next = async () => {
      if (index < this._middlewares.length) {
        const middleware = this._middlewares[index++]
        try {
          await middleware(intent, next)
        } catch (e) {
          console.error('[GlobalIntentRouter] Middleware error:', e)
        }
      } else {
        // 中间件链结束，分发到处理器
        await this._dispatch(intent.type, intent)
      }
    }

    await next()
    return intent
  }

  /**
   * 分发意图到注册的处理器
   */
  async _dispatch(intentType, intent) {
    const handlers = this._handlers.get(intentType) || []
    const wildcardHandlers = this._handlers.get('*') || []
    const allHandlers = [...handlers, ...wildcardHandlers]

    for (const entry of allHandlers) {
      try {
        await entry.handler(intent, intent.context)
        if (entry.once) {
          this.off(intentType, entry.handler)
        }
      } catch (e) {
        console.error(`[GlobalIntentRouter] Handler error for ${intentType}:`, e)
      }
    }
  }

  /**
   * 获取意图优先级
   */
  getIntentPriority(intentType) {
    return ARBITRATION_PRIORITY[intentType] ?? 0
  }

  /**
   * 检查是否需要双击确认
   */
  requiresDoubleConfirm(intentType) {
    return DOUBLE_CONFIRM_INTENTS.has(intentType)
  }

  /**
   * 获取统计信息
   */
  getStats() {
    return { ...this._stats }
  }

  /**
   * 重置路由器状态
   */
  reset() {
    this.cancelPendingConfirm()
    this._pendingIntents = []
    this._confirmedIntents.clear()
    this._stats = { totalRouted: 0, confirmed: 0, cancelled: 0, conflicts: 0 }
  }

  /**
   * 销毁路由器
   */
  destroy() {
    this.reset()
    this._handlers.clear()
    this._middlewares = []
    this._filters = []
  }

  _log(...args) {
    if (this.options.debugMode) {
      console.log('[GlobalIntentRouter]', ...args)
    }
  }
}

// 单例工厂
let _instance = null

export function createGlobalIntentRouter(options = {}) {
  _instance = new GlobalIntentRouter(options)
  return _instance
}

export function getGlobalIntentRouter() {
  if (!_instance) {
    _instance = new GlobalIntentRouter()
  }
  return _instance
}

export default GlobalIntentRouter
