<template>
  <div class="competition-golden-task">
    <div class="task-header">
      <h3>🏆 比赛黄金任务：水利Cesium场景</h3>
      <div class="connection-status" :class="{ connected: isConnected }">
        {{ isConnected ? '已连接' : '未连接' }}
      </div>
    </div>

    <!-- 状态显示 -->
    <div class="task-state-bar">
      <span class="state-label">任务状态:</span>
      <span class="state-value" :class="stateClass">{{ taskState }}</span>
      <span v-if="currentTaskId" class="task-id">ID: {{ currentTaskId.slice(0, 12) }}</span>
    </div>

    <!-- 识别文本 -->
    <div v-if="recognizedText" class="recognized-text">
      <span class="label">语音识别:</span> {{ recognizedText }}
    </div>

    <!-- 选中对象 -->
    <div v-if="selectedTarget" class="selected-target">
      <span class="label">选中对象:</span> {{ selectedTarget.displayName }}
      <span class="confidence">(置信度: {{ (selectedTarget.confidence * 100).toFixed(0) }}%)</span>
    </div>

    <!-- 确认请求 -->
    <div v-if="confirmation" class="confirmation-panel">
      <p class="confirm-text">{{ confirmation.humanReadableSummary }}</p>
      <div class="confirm-actions">
        <button class="btn-confirm" @click="handleConfirm(true)">确认执行</button>
        <button class="btn-cancel" @click="handleConfirm(false)">取消</button>
      </div>
    </div>

    <!-- 动作执行结果 -->
    <div v-if="actionResult" class="action-result" :class="{ success: actionResult.success, error: !actionResult.success }">
      {{ actionResult.summary || actionResult.error }}
    </div>

    <!-- 控制按钮 -->
    <div v-if="showSimulationControls" class="control-buttons">
      <button @click="simulateGesturePointer" :disabled="!isConnected">👆 模拟手势指向</button>
      <button @click="simulateSpeech" :disabled="!isConnected">🎤 模拟语音"分析这里"</button>
      <button @click="simulateCorrect" :disabled="!isConnected">🔄 模拟纠错"不是这里"</button>
      <button @click="simulateUndo" :disabled="!isConnected">↩️ 模拟撤销</button>
    </div>

    <!-- 日志 -->
    <div class="task-log">
      <div class="log-title">任务日志</div>
      <div class="log-entries">
        <div v-for="(entry, i) in taskLog" :key="i" class="log-entry">
          <span class="log-time">{{ entry.time }}</span>
          <span class="log-msg">{{ entry.msg }}</span>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
/**
 * 比赛黄金任务组件
 *
 * 演示完整闭环：
 * 1. 手势指向水库 → 2. 语音"分析这里未来六小时的淹没风险"
 * 3. 系统绑定"这里" → 4. 确认 → 5. 执行
 * 6. 纠错"不是这里" → 7. 重新选择 → 8. 撤销
 *
 * 复用正式应用提供的全局 Web SDK 实例；本组件不注册动作、不建立连接。
 */

export default {
  name: 'CompetitionGoldenTask',
  inject: {
    assistantClient: { default: null },
  },
  data() {
    return {
      isConnected: false,
      taskState: 'IDLE',
      currentTaskId: '',
      recognizedText: '',
      selectedTarget: null,
      confirmation: null,
      actionResult: null,
      taskLog: [],
      assistantUnsubscribers: [],
    }
  },
  computed: {
    assistant() {
      return this.assistantClient
    },
    showSimulationControls() {
      return process.env.NODE_ENV !== 'production'
        && process.env.VUE_APP_COMPETITION_SIMULATION_CONTROLS === 'true'
    },
    stateClass() {
      return `state-${this.taskState.toLowerCase()}`
    }
  },
  mounted() {
    this.attachAssistant()
  },
  beforeDestroy() {
    this.assistantUnsubscribers.forEach(unsubscribe => unsubscribe())
  },
  methods: {
    attachAssistant() {
      if (!this.assistant) {
        this.log('正式全局 SDK 尚不可用')
        return
      }
      this.isConnected = this.assistant.isConnected
      this.assistantUnsubscribers.push(this.assistant.onConnect(() => {
        this.isConnected = true
        this.log('SDK已连接')
      }))
      this.assistantUnsubscribers.push(this.assistant.onDisconnect(() => {
        this.isConnected = false
        this.log('SDK已断开')
      }))
      this.assistantUnsubscribers.push(this.assistant.onStateChange((state, taskId) => {
        this.taskState = state
        this.currentTaskId = taskId
        this.log(`任务状态变更: ${state} (${taskId.slice(0, 8)})`)
      }))
      this.assistantUnsubscribers.push(this.assistant.onConfirmationRequest((req) => {
        this.confirmation = req
        this.log(`确认请求: ${req.humanReadableSummary}`)
      }))
      this.assistantUnsubscribers.push(this.assistant.onError((err) => {
        this.log(`错误: ${err.errorCode} - ${err.errorMessage}`)
      }))
    },

    // 模拟手势指向
    simulateGesturePointer() {
      const entity = window.viewer && window.viewer.selectedEntity
      const businessData = entity && entity.monitoItems && entity.monitoItems.data
      const rawType = entity && (entity.objectType || entity.categories || (businessData && businessData.categories))
      const objectType = ['reservoir', 'regulating', 'regulatingReservoir'].includes(rawType)
        ? 'reservoir'
        : (['region', 'district', 'industrial', 'protection'].includes(rawType) ? 'region' : '')
      if (!entity || !objectType) {
        this.log('请先在正式场景选择水库或区域')
        return
      }
      this.selectedTarget = {
        objectId: String((businessData && businessData.id) || entity.id),
        objectType,
        displayName: entity.name || (businessData && businessData.name) || String(entity.id),
        confidence: 0.92,
      }
      this.assistant.updatePointerTarget({
        objectId: this.selectedTarget.objectId,
        objectType: this.selectedTarget.objectType,
        displayName: this.selectedTarget.displayName,
        confidence: 0.92,
        screenX: 640,
        screenY: 360,
        timestamp: Date.now(),
      })
      this.log(`手势指向: ${this.selectedTarget.displayName}`)
    },

    // 模拟语音
    simulateSpeech() {
      const text = '分析这里未来六小时的淹没风险'
      this.recognizedText = text
      this.assistant.reportSpeechTranscript(text, true)
      this.log(`语音: "${text}"`)
    },

    // 模拟纠错
    simulateCorrect() {
      if (this.currentTaskId) {
        this.assistant.correctTask(this.currentTaskId)
        this.selectedTarget = null
        this.log('纠错: "不是这里"')
      }
    },

    // 模拟撤销
    simulateUndo() {
      if (this.currentTaskId) {
        this.assistant.undoLastAction(this.currentTaskId)
        this.log('撤销: "撤销上一步"')
      }
    },

    // 确认处理
    handleConfirm(accepted) {
      if (this.confirmation) {
        this.assistant.confirmTask(this.confirmation.taskId, accepted)
        this.log(accepted ? '用户确认' : '用户拒绝')
        this.confirmation = null
      }
    },

    log(msg) {
      const time = new Date().toLocaleTimeString('zh-CN')
      this.taskLog.unshift({ time, msg })
      if (this.taskLog.length > 50) this.taskLog.pop()
    },
  },
  watch: {
    'actionResult'() {},
  },
}
</script>

<style scoped>
.competition-golden-task {
  padding: 16px;
  background: rgba(6, 17, 31, 0.9);
  border: 1px solid #214b72;
  border-radius: 12px;
  color: #eaf7ff;
  font-size: 14px;
}
.task-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px; }
.task-header h3 { margin: 0; font-size: 16px; color: #59f3ff; }
.connection-status { padding: 2px 8px; border-radius: 4px; background: #333; }
.connection-status.connected { background: #0a5; }
.task-state-bar { margin-bottom: 8px; }
.state-label { color: #93b8d4; }
.state-value { font-weight: bold; margin-left: 4px; }
.state-idle { color: #93b8d4; }
.state-listening { color: #59f3ff; }
.state-confirming { color: #ff0; }
.state-executing { color: #f80; }
.state-completed { color: #0f0; }
.state-error { color: #f00; }
.state-cancelled { color: #f66; }
.task-id { margin-left: 8px; color: #5e7d97; font-size: 12px; }
.recognized-text, .selected-target { margin: 4px 0; }
.label { color: #93b8d4; }
.confirmation-panel {
  margin: 8px 0; padding: 8px; background: rgba(255, 255, 0, 0.1);
  border: 1px solid #660; border-radius: 8px;
}
.confirm-text { margin: 0 0 8px; }
.confirm-actions { display: flex; gap: 8px; }
.btn-confirm, .btn-cancel { padding: 4px 12px; border: none; border-radius: 4px; cursor: pointer; }
.btn-confirm { background: #0a5; color: #fff; }
.btn-cancel { background: #a00; color: #fff; }
.action-result { margin: 4px 0; padding: 4px 8px; border-radius: 4px; }
.action-result.success { background: rgba(0, 255, 0, 0.1); color: #0f0; }
.action-result.error { background: rgba(255, 0, 0, 0.1); color: #f00; }
.control-buttons { display: flex; gap: 8px; margin: 8px 0; flex-wrap: wrap; }
.control-buttons button { padding: 6px 12px; background: #214b72; color: #eaf7ff; border: none; border-radius: 6px; cursor: pointer; }
.control-buttons button:disabled { opacity: 0.5; cursor: not-allowed; }
.task-log { margin-top: 12px; }
.log-title { color: #59f3ff; margin-bottom: 4px; }
.log-entries { max-height: 200px; overflow-y: auto; }
.log-entry { display: flex; gap: 8px; font-size: 12px; margin: 2px 0; }
.log-time { color: #5e7d97; }
.log-msg { color: #93b8d4; }
</style>
