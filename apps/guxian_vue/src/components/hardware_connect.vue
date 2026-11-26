<!--
  @deprecated 此文件的功能已迁移至:
    - src/services/voiceService.js (STT + TTS + 命令执行)
    - src/services/gestureService.js (手势处理 + 虚拟光标)
    - src/components/SmartOrb.vue (Orb动画 + 对话面板UI)
  
  保留此文件仅供代码参考。验证新系统稳定后可删除。
-->
<template>
  <div class="hardware-layer">
    <transition name="fade-slow">
      <div v-if="uiMode === 'hidden'" class="connect-panel-unified" :class="{ 'connected': isConnected }">

        <div class="status-indicator">
          <div class="dot" :class="isConnected ? 'green-glow' : 'red-blink'"></div>
          <span class="status-text">{{ isConnected ? '终端已连接' : (isScanning ? '正在扫描...' : '设备未连接') }}</span>
        </div>

        <div class="action-group">
          <template v-if="!isConnected">
            <button
              class="action-btn connect-btn"
              @click="scanDevices"
              :disabled="isScanning"
            >
              <span v-if="isScanning" class="scanning-spinner"></span>
              {{ isScanning ? '扫描中...' : '🔍 扫描设备' }}
            </button>
            <button class="action-btn mode-btn" @click="enterNormalMode">
              🖱️ 鼠标模式
            </button>
          </template>

          <template v-else>
            <button class="action-btn disconnect-btn" @click="disconnectLAN">
              ❌ 断开连接
            </button>

            <button class="action-btn mode-btn" @click="enterNormalMode">
              🖱️ 鼠标模式
            </button>
          </template>
        </div>

        <!-- 发现的设备列表 -->
        <transition name="fade-slow">
          <div v-if="discoveredDevices.length > 0 && !isConnected" class="device-list">
            <div
              v-for="device in discoveredDevices"
              :key="device.host"
              class="device-item clickable-area"
              @click="connectToDevice(device)"
            >
              <span class="device-icon">🖥️</span>
              <div class="device-info">
                <span class="device-name">{{ device.name }}</span>
                <span class="device-addr">{{ device.host }} ({{ device.ip }})</span>
              </div>
              <span class="device-arrow">→</span>
            </div>
          </div>
        </transition>

          <transition name="fade-slow">
            <div v-if="scanError && !isScanning" class="scan-error">
              ⚠️ {{ scanError }}
            </div>
          </transition>

      </div>


    </transition>

    <transition name="slide-up">
      <div v-if="isConnected && uiMode === 'hidden'" class="standby-bar" @click="enterVoiceMode">
        <div class="pulse-dot"></div>
        <span>系统待机中 - 握拳唤醒 或 点击此处进入</span>
      </div>
    </transition>

    <transition name="fade-slow">
      <div v-if="uiMode === 'voice' || uiMode === 'cockpit'" class="pure-voice-layer">
        <div class="immersive-bg">
          <div class="tech-grid"></div>
          <div class="deep-water-glow"></div>
          <div class="wave-line w1"></div>
          <div class="wave-line w2"></div>
          <div class="wave-line w3"></div>
        </div>

        <div v-if="uiMode === 'voice'" class="exit-l0-btn voice-layer-el clickable-area" @click="exitSystem">
          <span class="icon">🔙</span>
          <span class="text">系统待机</span>
        </div>

        <div class="voice-center-container" :class="{ 'blur-bg': uiMode === 'cockpit' }">
          <div class="mode-hint">再次握拳(0.5s) 进入驾驶舱 | 手势"5" 滚动页面</div>

          <div class="ai-avatar voice-layer-el clickable-area"
               :class="{ 'listening': isListening, 'speaking': isAiSpeaking }"
               @click="toggleVoiceInput">
            <div class="core-light"></div>
            <div class="outer-ring"></div>
            <div class="pulse-ring"></div>
          </div>

          <div class="enter-cockpit-btn voice-layer-el clickable-area" @click="enterCockpitMode">
            🚀 进入智能驾驶舱
          </div>

          <div class="chat-box voice-layer-el">
            <div class="chat-history" ref="chatList">
              <div v-for="(msg, index) in chatHistory" :key="index" class="chat-message" :class="msg.role">
                <div class="avatar">{{ msg.role === 'user' ? '👤' : '🤖' }}</div>
                <div class="content">{{ msg.text }}</div>
              </div>
            </div>

            <div class="voice-input-bar clickable-area">
              <div class="mic-icon" :class="{ 'active': isListening }" @click="toggleVoiceInput">
                {{ isListening ? '🎙️ 正在聆听...' : '👆 点击或手势"2"开启语音' }}
              </div>

              <input
                  type="text"
                  class="realtime-text-input clickable-area"
                  v-model="voiceTextDisplay"
                  @focus="stopKDXF"
                  @keyup.enter="handleManualSubmit"
                  placeholder="点击此处输入指令..."
              />

              <div class="input-tip">提示：手势"3" / 沉默3s / 回车 发送</div>
            </div>
          </div>
        </div>
      </div>
    </transition>

    <transition name="zoom">
      <div v-if="uiMode === 'cockpit'" class="app-selector-overlay cockpit-layer-el">
        <div class="menu-container">
          <div class="cockpit-header">
            <div class="app-title">🚀 古贤智能驾驶舱</div>
            <div class="sub-title">Guxian Water Conservancy Intelligent Cockpit</div>
          </div>

          <div class="cockpit-body">
            <div class="section-label">业务全景控制</div>
            <div class="grid-container">
              <div class="app-item menu-item clickable-area" @click="callParent('handleMaintenance')">
                <div class="icon">🛠️</div><span>运维管理</span>
              </div>
              <div class="app-item menu-item clickable-area" @click="callParent('handleEmergency')">
                <div class="icon">🚨</div><span>应急管理</span>
              </div>
              <div class="app-item menu-item clickable-area" @click="callParent('handleProjectManagement')">
                <div class="icon">📋</div><span>工程管理</span>
              </div>
              <div class="app-item menu-item clickable-area" @click="callParent('handleSmartConstruction')">
                <div class="icon">🏗️</div><span>智能建造</span>
              </div>
              <div class="app-item menu-item clickable-area" @click="callParent('handleOperationDispatch')">
                <div class="icon">📢</div><span>通知公告</span>
              </div>
              <div class="app-item menu-item clickable-area" @click="callParent('showComprehensiveMonitoring')">
                <div class="icon">📊</div><span>综合监控</span>
              </div>
              <div class="app-item menu-item clickable-area" @click="callParent('showWaterSupplyScale')">
                <div class="icon">💧</div><span>供水规模</span>
              </div>
              <div class="app-item menu-item clickable-area" @click="callParent('showWaterDistributionLines')">
                <div class="icon">🚰</div><span>运行调度</span>
              </div>
            </div>

            <div class="divider"></div>

            <div class="section-label">AI 知识库调用</div>
            <div class="ai-container">
              <div class="ai-card menu-item clickable-area" @click="callParentAI('engineering')">
                <div class="ai-icon">📘</div><div class="ai-info">工程设计</div>
              </div>
              <div class="ai-card menu-item clickable-area" @click="callParentAI('safety')">
                <div class="ai-icon">🛡️</div><div class="ai-info">施工安全</div>
              </div>
              <div class="ai-card menu-item clickable-area" @click="callParentAI('scheduling')">
                <div class="ai-icon">🧠</div><div class="ai-info">运行调度</div>
              </div>
            </div>
          </div>

          <div class="bottom-bar">
            <div class="hint-text">💡 提示：手势 "3" (拜拜) 返回语音界面 | 握拳关闭系统</div>
            <button class="close-system-btn menu-item close-item clickable-area" @click="exitSystem">
              ❌ 关闭系统
            </button>
          </div>
        </div>
      </div>
    </transition>

    <div
        class="virtual-cursor"
        v-show="isConnected"
        :style="[
        { left: cursorX + 'px', top: cursorY + 'px' },
        cursorDynamicStyle
      ]"
        :class="{
        'clicking': isClicking,
        'scrolling': isScrolling,
        'snapped': isSnapped,
        'fisting': currentGesture === 4,
        'inactive': !isCursorActive
      }"
    >
      <div class="cursor-point"></div>
      <div class="cursor-label" v-if="gestureName">{{ gestureName }}</div>
      <div class="action-progress" v-if="gestureTimer && (currentGesture === 4)"></div>
      <div class="scroll-icon" v-if="isScrolling">↕️</div>
      <div class="cursor-magnet-icon" v-if="isSnapped">⚡</div>
    </div>

    <div v-if="showControlStatus" class="control-osd">{{ controlStatusText }}</div>
  </div>
</template>

<script>
import { discoverDevices, Rock5aConnection } from '@/utils/lan_discovery.js';
import { Rock5aAudioReceiver } from '@/utils/rock5a_audio.js';

// =================================================================
// 配置区域：硅基流动 (SiliconFlow) / CosyVoice2
// =================================================================
const API_GATEWAY_URL = (process.env.VUE_APP_API_GATEWAY_URL || '').replace(/\/$/, '');
const API_GATEWAY_TOKEN = process.env.VUE_APP_API_GATEWAY_TOKEN || '';
const ASR_SESSION_PATH = '/v1/audio/transcriptions/session';
const TTS_API_PATH = '/v1/audio/speech';

// [关键修正] 使用文档中明确的 Model ID
const TTS_MODEL = 'FunAudioLLM/CosyVoice2-0.5B';

// [关键修正] 使用文档枚举中的完整 Voice ID
const TTS_VOICE = 'FunAudioLLM/CosyVoice2-0.5B:anna';

function gatewayEndpoint(path) {
  if (!API_GATEWAY_URL || !/^https?:\/\//i.test(API_GATEWAY_URL)) return '';
  return `${API_GATEWAY_URL}${path}`;
}

export default {
  name: "HardwareConnect",
  data() {
    return {
      // -- LAN 连接状态（替代串口）--
      isConnected: false,
      isScanning: false,
      discoveredDevices: [],
      scanError: '',
      rock5a: null,       // Rock5aConnection 实例
      audioReceiver: null, // Rock5aAudioReceiver 实例

      // -- UI 模式 --
      uiMode: 'hidden',

      // -- 光标 --
      cursorX: window.innerWidth / 2, cursorY: window.innerHeight / 2,
      targetCursorX: window.innerWidth / 2, targetCursorY: window.innerHeight / 2,

      baseSmoothing: 0.08,
      maxSmoothing: 0.45,

      cursorDynamicStyle: { transition: 'none' },
      isCursorActive: false,
      cursorIdleTimer: null,

      // -- 手势 --
      currentGesture: 1, gestureName: '',
      isClicking: false, isScrolling: false, isSnapped: false,
      controlEnabled: false,
      showControlStatus: false,
      controlStatusText: '',
      voiceToggleLock: false,
      snapRadius: 100,

      gestureTimer: null,
      fistLock: false,
      clickSafetyLock: false,

      lastByeByeTime: 0,
      scrollStartY: 0,
      lastClickTime: 0,

      // -- 语音 --
      isListening: false, isAiSpeaking: false, voiceTextDisplay: '',
      chatHistory: [{ role: 'ai', text: '你好，我是古贤水利智能助手。捏指开启语音，或者直接下方打字输入。' }],

      // -- STT --
      xfWebSocket: null,
      asrAppId: '',

      // -- TTS --
      ttsAudioCtx: null,
      ttsSource: null,
      ttsAbortController: null,

      // -- 磁吸选择器 --
      magneticSelectors: [
        '.clickable-area', 'button', '.el-button', '[role="button"]',
        '.menu-item', '.close-item', '.orb-core', '.el-select',
        '.el-input__inner', '.el-switch', 'input', 'a', 'area',
        '.close', '.el-dialog__headerbtn', '[onclick]',
        '.exit-l0-btn', '.enter-cockpit-btn', '.mic-icon', '.main-connect-btn',
        '.action-btn'
      ],
      lastHoveredElement: null
    };
  },

  mounted() {
    window.addEventListener('keydown', this.handleGlobalKeydown);
    // 页面加载后自动开始扫描
    this.scanDevices();
  },

  beforeDestroy() {
    window.removeEventListener('keydown', this.handleGlobalKeydown);
    this.disconnectLAN();
    this.stopTTS();
    if (this._controlStatusTimer) clearTimeout(this._controlStatusTimer);
  },

  updated() {
    if (this.$refs.chatList) this.$refs.chatList.scrollTop = this.$refs.chatList.scrollHeight;
  },

  methods: {
    // ==========================================
    // [新增] 强力音频解锁 (解决 iOS/蓝牙 无声的核心)
    // ==========================================
    unlockAudioContext() {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!this.ttsAudioCtx) {
        this.ttsAudioCtx = new AC({ sampleRate: 32000 });
      }
      if (this.ttsAudioCtx.state === 'suspended') {
        this.ttsAudioCtx.resume();
      }

      // [修改] 增加静音时长到 0.1秒 (3200采样)，确保蓝牙通道被激活
      const buffer = this.ttsAudioCtx.createBuffer(1, 3200, 32000);
      const source = this.ttsAudioCtx.createBufferSource();
      source.buffer = buffer;
      source.connect(this.ttsAudioCtx.destination);
      source.start(0);
      console.log("Audio Engine Unlocked/Warmed up");
    },

    // =================================================================
    // LAN 设备发现与连接（替代 Web Serial）
    // =================================================================

    /**
     * 扫描局域网中的 Rock5a 设备
     */
    async scanDevices() {
      if (this.isScanning) return;
      this.isScanning = true;
      this.scanError = '';
      this.discoveredDevices = [];

      try {
        const result = await discoverDevices();
        if (result.error) {
          this.scanError = result.error;
        } else if (result.found && result.devices.length > 0) {
          this.discoveredDevices = result.devices;
          // 自动连接第一个发现的设备
          this.connectToDevice(result.devices[0]);
        } else {
          this.scanError = '未发现 Rock5a 设备，请确保在同一局域网内';
        }
      } catch (e) {
        this.scanError = '扫描失败: ' + e.message;
      } finally {
        this.isScanning = false;
      }
    },

    /**
     * 手动选择设备并连接
     */
    connectToDevice(device) {
      if (this.rock5a) {
        this.rock5a.disconnect();
      }

      this.rock5a = new Rock5aConnection();

      // 手势回调
      this.rock5a.onGesture((payload) => {
        this.handleGesturePayload(payload);
      });

      // 音频回调
      this.audioReceiver = new Rock5aAudioReceiver();
      this.rock5a.onAudioChunk((arrayBuffer) => {
        if (this.audioReceiver) {
          this.audioReceiver.feed(arrayBuffer);
        }
      });

      // 连接回调
      this.rock5a.onConnected(() => {
        this.isConnected = true;
        this.discoveredDevices = [];
        console.log('[LAN] 已连接到 Rock5a');
      });

      this.rock5a.onDisconnected(() => {
        this.isConnected = false;
        console.log('[LAN] Rock5a 连接断开');
      });

      this.rock5a.connect(device);
    },

    /**
     * 断开 LAN 连接
     */
    disconnectLAN() {
      if (this.audioReceiver) {
        this.audioReceiver.stop();
        this.audioReceiver = null;
      }
      if (this.rock5a) {
        this.rock5a.disconnect();
        this.rock5a = null;
      }
      this.isConnected = false;
      this.uiMode = 'hidden';
    },

    /**
     * 处理来自 LocalWSServer 的手势 payload
     * payload 格式: {gesture: "open_palm"|"fist"|"pinch"|"wave"|"ok"|..., x: 0.52, y: 0.38, timestamp: 1234, is_active: true}
     *
     * 将 RKNN 22 种手势映射到硬件层认识的 5 种基础手势:
     *   1 = MOVE (默认, open_palm / 无手势)
     *   2 = PINCH/CLICK (捏合)
     *   3 = WAVE/BYE (拜拜/发送)
     *   4 = FIST (握拳)
     *   5 = SCROLL (滚动)
     */
    handleGesturePayload(payload) {
      if (!payload) return;

      // 解析双手 payload (新格式) 或兼容旧单手势格式
      let right, left
      if (payload.right) {
        right = payload.right
        left  = payload.left || { gesture: '无', x: 0.5, y: 0.5, is_active: false }
      } else {
        right = {
          gesture: payload.gesture || '无',
          x: parseFloat(payload.x) || 0.5,
          y: parseFloat(payload.y) || 0.5,
          is_active: payload.is_active || false
        }
        left = { gesture: '无', x: 0.5, y: 0.5, is_active: false }
      }

      // control_enabled 状态指示
      if (payload.control_enabled !== undefined && payload.control_enabled !== this.controlEnabled) {
        this.controlEnabled = payload.control_enabled
        this.controlBanner = payload.control_enabled ? '手势控制已启用' : '手势控制已禁用'
        this.showControlBanner = true
        setTimeout(() => { this.showControlBanner = false }, 3000)
      }

      this.refreshCursorActivity();

      const rawX = (1.0 - parseFloat(right.x)) * window.innerWidth;
      const rawY = parseFloat(right.y) * window.innerHeight;

      // 手势映射
      const gestureMap = {
        '张开手掌':  { code: 1, name: '光标' },
        '捏合':      { code: 2, name: '点击' },
        '握拳':      { code: 4, name: '唤醒语音' },
        '挥手':      { code: 3, name: '返回' },
        '大拇指朝上':{ code: 3, name: '确认发送' },
        '食指弯曲':  { code: 5, name: '滚轮' },
        '胜利':      { code: 6, name: '语音发送' },
        '无':        { code: 1, name: '' },
      };

      // 向后兼容：英文手势名称
      const gestureMapEN = {
        'open_palm':  { code: 1, name: '' },
        'pinch':      { code: 2, name: '点击' },
        'fist':       { code: 4, name: '握拳' },
        'wave':       { code: 3, name: '返回' },
        'thumb_up':   { code: 3, name: '确认发送' },
        'ok':         { code: 3, name: '确认发送' },
        'five':       { code: 5, name: '滚轮' },
        'peace':      { code: 6, name: '语音发送' },
        'none':       { code: 1, name: '' },
      };

      const rawGesture = right.gesture || '无';
      const mapped = gestureMap[rawGesture] || gestureMapEN[rawGesture] || { code: 1, name: rawGesture };
      const gesture = mapped.code;

      // control_enabled 状态指示
      if (payload.control_enabled !== undefined && payload.control_enabled !== this.controlEnabled) {
        this.controlEnabled = payload.control_enabled;
        this.controlStatusText = this.controlEnabled ? '手势控制已启用' : '手势控制已禁用';
        this.showControlStatus = true;
        if (this._controlStatusTimer) clearTimeout(this._controlStatusTimer);
        this._controlStatusTimer = setTimeout(() => { this.showControlStatus = false; }, 3000);
      }

      // 滚动模式（手势 5 / five）
      if (gesture === 5) {
        if (!this.isScrolling) { this.isScrolling = true; this.scrollStartY = rawY; }
        const deltaY = rawY - this.scrollStartY;
        window.scrollBy(0, deltaY * 2.5);
        this.scrollStartY = rawY;
        this.currentGesture = 5;
        this.updateGestureName(5);
        return;
      } else {
        this.isScrolling = false;
      }

      // 光标平滑
      const dist = Math.hypot(rawX - this.targetCursorX, rawY - this.targetCursorY);
      if (dist >= 3) {
        let dynamicFactor = this.baseSmoothing + (dist / 200) * (this.maxSmoothing - this.baseSmoothing);
        dynamicFactor = Math.min(dynamicFactor, this.maxSmoothing);
        this.targetCursorX = this.lerp(this.targetCursorX, rawX, dynamicFactor);
        this.targetCursorY = this.lerp(this.targetCursorY, rawY, dynamicFactor);
      }

      const physicsPos = this.calculateSoftMagnetism(this.targetCursorX, this.targetCursorY);
      this.cursorX = physicsPos.x;
      this.cursorY = physicsPos.y;
      this.isSnapped = physicsPos.snapped;

      this.cursorDynamicStyle = { transition: 'none' };
      this.updateHoverState(this.cursorX, this.cursorY);

      if (this.currentGesture !== gesture) {
        this.currentGesture = gesture;
        this.updateGestureName(gesture);
      }

      this.handleAction(gesture);
    },

    // [修正] 鼠标模式：仅切换 UI 状态，不伪造硬件连接状态
    enterNormalMode() {
      // 不修改 isConnected 状态，让指示灯保持红色
      // 直接进入语音交互层
      this.isCursorActive = false; // 鼠标模式下不需要虚拟光标活跃
      this.enterVoiceMode();
    },

    // 1. 状态机
    manualTrigger() {
      if (!this.isConnected) { this.isConnected = true; this.isCursorActive = true; }
      if (this.uiMode === 'hidden') this.enterVoiceMode();
      else if (this.uiMode === 'voice') this.enterCockpitMode();
      else this.exitSystem();
    },
    // [新增] 全局按键处理：ESC 退出
    handleGlobalKeydown(e) {
      if (e.key === 'Escape') {
        // 只有在非隐藏模式下（语音或驾驶舱），ESC 才生效
        if (this.uiMode !== 'hidden') {
          this.exitSystem();
        }
      }
    },

    enterVoiceMode() { this.uiMode = 'voice'; this.activateSafetyLock(); },
    enterCockpitMode() { this.uiMode = 'cockpit'; this.activateSafetyLock(); },
    activateSafetyLock() { this.clickSafetyLock = true; setTimeout(() => { this.clickSafetyLock = false; }, 1000); },
    exitCockpit() { this.uiMode = 'voice'; },
    // [修改] 退出系统：增加参数，决定是否强制停止 TTS
    exitSystem(forceStopAudio = true) {
      this.uiMode = 'hidden';
      this.stopKDXF();
      // 只有在非指令跳转（如手动点关闭）时才强制掐断语音
      // 如果 forceStopAudio 传 false，语音会继续播放完
      if (forceStopAudio) {
        this.stopTTS();
      }
    },

    // 2. 数据处理
    refreshCursorActivity() {
      this.isCursorActive = true;
      if (this.cursorIdleTimer) clearTimeout(this.cursorIdleTimer);
      this.cursorIdleTimer = setTimeout(() => { this.isCursorActive = false; }, 3000);
    },


    calculateSoftMagnetism(x, y) {
      let els = document.querySelectorAll(this.magneticSelectors.join(','));
      let minD = Infinity, closestEl = null;

      els.forEach(el => {
        if (!el || typeof el.closest !== 'function') return;
        if (this.uiMode === 'hidden') { if (!el.closest('.connect-panel-unified') && !el.closest('.standby-bar')) return; }
        if (this.uiMode === 'voice') { if (el.closest('.app-selector-overlay') || !el.closest('.pure-voice-layer')) return; }
        if (this.uiMode === 'cockpit') { if (!el.closest('.app-selector-overlay')) return; }

        const r = el.getBoundingClientRect();
        if (r.width === 0 || r.height === 0 || r.bottom < 0 || r.top > window.innerHeight) return;

        let cx = r.left + r.width / 2;
        let cy = r.top + r.height / 2;
        let d = Math.hypot(x - cx, y - cy);

        if (d < this.snapRadius && d < minD) { minD = d; closestEl = { cx, cy, r }; }
      });

      if (closestEl) {
        let strength = 1 - (minD / this.snapRadius);
        strength = Math.pow(strength, 2);
        const pullFactor = strength * 0.6;
        return { x: this.lerp(x, closestEl.cx, pullFactor), y: this.lerp(y, closestEl.cy, pullFactor), snapped: true };
      }
      return { x: x, y: y, snapped: false };
    },

    handleAction(g) {
      const now = Date.now();
      const marginX = window.innerWidth * 0.1;
      const marginY = window.innerHeight * 0.1;
      const isOutsideSafeZone = this.cursorX < marginX || this.cursorX > (window.innerWidth - marginX) || this.cursorY < marginY || this.cursorY > (window.innerHeight - marginY);

      if (this.uiMode === 'voice' && isOutsideSafeZone) { this.resetTimers(); return; }
      if (isOutsideSafeZone && (g === 3 || g === 4)) { this.resetTimers(); return; }

      // 2: 点击
      if (g === 2) {
        if (this.clickSafetyLock) return;
        if (this.uiMode === 'voice') {
          if (now - this.lastClickTime > 800) {
            this.lastClickTime = now;
            this.isClicking = true;
            this.triggerNativeClick(this.cursorX, this.cursorY);

            // [修改点] 捏指瞬间，解锁音频
            this.unlockAudioContext();

            if (!this.isListening) {
              this.stopTTS(); // 打断说话
              this.startKDXF(); // 开始听
            }
            setTimeout(() => { this.isClicking = false; }, 200);
          }
        } else {
          this.isClicking = true;
          if (now - this.lastClickTime > 500) {
            this.triggerNativeClick(this.cursorX, this.cursorY);
            this.lastClickTime = now;
          }
        }
      } else {
        if (this.uiMode !== 'voice') this.isClicking = false;
      }


      // 3: 拜拜 (挥手) -> 发送指令 或 退出
      // 3: 拜拜 (挥手) -> 发送指令 或 退出
      if (g === 3) {
        if (now - this.lastByeByeTime > 1500) {
          this.lastByeByeTime = now;

          if (this.uiMode === 'cockpit') {
            this.exitCockpit();
          } else if (this.uiMode === 'voice') {
            // [修正] 如果输入框有字，视为确认发送；没字视为退出/停止
            if (this.voiceTextDisplay && this.voiceTextDisplay.length > 0) {
              this.handleManualSubmit(); // <--- 加上这一行
            } else {
              this.stopKDXF();
              this.stopTTS();
            }
          }
        }
      }

      // 4: 握拳
      if (g === 4) {
        if (this.fistLock) return;
        if (!this.gestureTimer) {
          this.gestureTimer = setTimeout(() => {
            if (this.uiMode === 'hidden') this.enterVoiceMode();
            else if (this.uiMode === 'voice') this.enterCockpitMode();
            else if (this.uiMode === 'cockpit') this.exitSystem();
            this.fistLock = true;
            this.gestureTimer = null;
          }, 500);
        }
      } else {
        this.resetTimers();
        if (this.fistLock && g !== 4) this.fistLock = false;
      }

      // 6: 胜利 -> 语音发送 (toggle)
      if (g === 6) {
        if (!this.voiceToggleLock) {
          this.voiceToggleLock = true;
          if (this.isListening) {
            this.handleVoiceSubmit();
          } else {
            this.startKDXF();
          }
        }
      } else {
        this.voiceToggleLock = false;
      }
    },

    resetTimers() {
      if (this.gestureTimer) { clearTimeout(this.gestureTimer); this.gestureTimer = null; }
      this.isClicking = false;
    },

    handleDualHand(right, left) {
      // 预留：双手手势处理
    },

    triggerNativeClick(x, y) {
      const cursorEl = document.querySelector('.virtual-cursor');
      if(cursorEl) cursorEl.style.display = 'none';
      let el = document.elementFromPoint(x, y);
      if(cursorEl) cursorEl.style.display = 'block';

      if (!el) return;
      let target = el.closest(this.magneticSelectors.join(','));
      if (!target) target = el;
      if (target.classList.contains('el-select') || target.closest('.el-select')) {
        let input = target.querySelector('input') || target.closest('.el-select').querySelector('input');
        if (input) target = input;
      }
      const opts = { view: window, bubbles: true, cancelable: true, clientX: x, clientY: y, button: 0, buttons: 1 };
      target.dispatchEvent(new PointerEvent('pointerdown', opts));
      target.dispatchEvent(new MouseEvent('mousedown', opts));
      if (typeof target.focus === 'function') target.focus();
      target.dispatchEvent(new PointerEvent('pointerup', opts));
      target.dispatchEvent(new MouseEvent('mouseup', opts));
      target.click();
    },


    callParent(methodName) {
      const p = this.$parent;
      // [修正] 传 false，不要杀掉正在说的语音
      if (p && typeof p[methodName] === 'function') {
        p[methodName]();
        this.exitSystem(false);
      } else {
        this.$emit('command', methodName);
        this.exitSystem(false);
      }
    },

    callParentAI(type) {
      const p = this.$parent;
      if (p && typeof p.openAssistant === 'function') {
        p.openAssistant(type);
        this.exitSystem(false); // [修正] 传 false
      }
    },

    handleManualSubmit() {
      if (!this.voiceTextDisplay) return;
      // [修改点] 键盘回车，解锁音频
      this.unlockAudioContext();
      this.executeCommand(this.voiceTextDisplay);
      this.voiceTextDisplay = '';
    },

    handleVoiceSubmit() {
      this.stopKDXF();
      if (!this.voiceTextDisplay) { if(this.uiMode==='voice') this.startKDXF(); return; }
      this.executeCommand(this.voiceTextDisplay);
      this.voiceTextDisplay = '';
    },

    executeCommand(text) {
      this.chatHistory.push({ role: 'user', text: text });
      this.isAiSpeaking = true;

      // 模拟思考延迟
      setTimeout(() => {
        let reply = "正在执行指令...";
        let matched = false;

        // ... (保持原本的指令匹配逻辑不变) ...
        if (text.includes('监控')) { this.callParent('showComprehensiveMonitoring'); matched=true; reply="已打开综合监控大屏。"; }
        else if (text.includes('调度')) { this.callParent('showWaterDistributionLines'); matched=true; reply="正在进入运行调度。"; }
        else if (text.includes('供水')) { this.callParent('showWaterSupplyScale'); matched=true; reply="为您显示供水规模数据。"; }
        else if (text.includes('建造')) { this.callParent('handleSmartConstruction'); matched=true; reply="进入智能建造模块。"; }
        else if (text.includes('运维')) { this.callParent('handleMaintenance'); matched=true; reply="进入运维管理模块。"; }
        else if (text.includes('应急')) { this.callParent('handleEmergency'); matched=true; reply="进入应急管理模块。"; }
        else if (text.includes('工程')) { this.callParent('handleProjectManagement'); matched=true; reply="进入工程管理模块。"; }
        else if (text.includes('通知')) { this.callParent('handleOperationDispatch'); matched=true; reply="正在查看通知公告。"; }
        else if (text.includes('退出') || text.includes('关闭')) { this.exitSystem(true); return; }
        else reply = `我已收到指令：${text}，正在为您查询相关知识库信息，请稍候。`;

        this.chatHistory.push({ role: 'ai', text: reply });

        // 1. 先播放声音
        this.startTTS(reply);

        if (matched) {
          // [关键修改] 延迟 2.5 秒再执行界面跳转
          // 这样保证 "进入工程管理模块" 这句话能说完
          setTimeout(() => {
            // 注意：这里我们不需要在 executeCommand 里调 callParent 了
            // 因为上面的 if 判断里已经调用了 callParent
            // 但我们需要修改 callParent，让它只发命令，不关界面
            // 或者在这里统一关闭界面
            this.exitSystem(false); // 此时声音应该播完了，或者 force=false 继续播
          }, 2500);
        }
      }, 500);
    },

    toggleVoiceInput() {
      // [修改点] 点击图标，解锁音频
      this.unlockAudioContext();
      if (this.isListening) this.stopKDXF();
      else this.startKDXF();
    },

    // ==========================================
    // STT (语音识别) — 使用 Rock5a reSpeaker 麦克风
    // ==========================================
    async startKDXF() {
      if (location.protocol !== 'https:' && location.hostname !== 'localhost' && location.hostname !== '127.0.0.1') {
        alert("语音功能必须在 HTTPS 环境下使用！当前协议是: " + location.protocol);
        return;
      }

      // 检查 Rock5a 音频接收器是否就绪
      if (!this.audioReceiver) {
        this.chatHistory.push({ role: 'ai', text: 'Rock5a 音频流未连接，请先连接设备。' });
        return;
      }
      if (!gatewayEndpoint(ASR_SESSION_PATH) || !API_GATEWAY_TOKEN) {
        this.chatHistory.push({ role: 'ai', text: 'API 网关尚未配置。' });
        return;
      }

      this.stopKDXF();  // 确保旧的连接完全关闭
      this.isListening = true;
      this.voiceTextDisplay = '正在聆听 (Rock5a 麦克风)...';

      // 启动音频接收器
      this.audioReceiver.start();

      // 签名只在后端网关生成，浏览器不读取上游 API Key。
      try {
        this.xfWebSocket = new WebSocket(await this.getWebSocketUrl());
      } catch (error) {
        this.isListening = false;
        this.audioReceiver.stop();
        this.voiceTextDisplay = '语音服务连接失败';
        console.error('[STT] session creation failed:', error);
        return;
      }

      this.xfWebSocket.onopen = () => {
        console.log("[STT] 讯飞 WebSocket 已连接 (Rock5a 音频源)");
        this.sendFirstFrame();
        // 音频帧就绪回调 — 直接送入讯飞
        if (this.audioReceiver) {
          this.audioReceiver.onFrameReady((base64Pcm) => {
            if (this.xfWebSocket && this.xfWebSocket.readyState === WebSocket.OPEN && this.isListening) {
              this.xfWebSocket.send(JSON.stringify({
                data: {
                  status: 1,
                  format: "audio/L16;rate=16000",
                  encoding: "raw",
                  audio: base64Pcm,
                }
              }));
            }
          });
        }
      };

      this.xfWebSocket.onmessage = (e) => this.handleXFResult(e.data);

      this.xfWebSocket.onerror = (e) => {
        console.error("[STT] 讯飞 WebSocket 错误:", e);
        if (this.isListening) {
          this.voiceTextDisplay = "连接异常";
          this.stopKDXF();
        }
      };

      this.xfWebSocket.onclose = () => {
        if (this.isListening) this.stopKDXF();
      };
    },

    stopKDXF() {
      this.isListening = false;
      if (this.audioReceiver) {
        this.audioReceiver.stop();
      }
      if (this.xfWebSocket && this.xfWebSocket.readyState === WebSocket.OPEN) {
        this.xfWebSocket.send(JSON.stringify({
          data: { status: 2, format: "audio/L16;rate=16000", audio: "", encoding: "raw" }
        }));
        this.xfWebSocket.close();
      }
      this.xfWebSocket = null;
    },

    handleXFResult(res) { let d = JSON.parse(res); if (d.code !== 0) return; if (d.data && d.data.result) { let s = "", w = d.data.result.ws; for (let i = 0; i < w.length; i++) s += w[i].cw[0].w; if (d.data.result.pgs === 'rpl') this.voiceTextDisplay = ''; this.voiceTextDisplay += s; if (d.data.status === 2) this.handleVoiceSubmit(); } },

    async getWebSocketUrl() {
      const response = await fetch(gatewayEndpoint(ASR_SESSION_PATH), {
        method: 'POST',
        headers: { Authorization: `Bearer ${API_GATEWAY_TOKEN}` },
      });
      if (!response.ok) throw new Error(`ASR session ${response.status}`);
      const session = await response.json();
      const signedUrl = new URL(session.url);
      if (signedUrl.protocol !== 'wss:' || signedUrl.hostname !== 'iat-api.xfyun.cn' || signedUrl.pathname !== '/v2/iat') {
        throw new Error('ASR session returned a forbidden endpoint');
      }
      this.asrAppId = String(session.appId || '');
      if (!this.asrAppId) throw new Error('ASR session missing appId');
      return signedUrl.toString();
    },

    sendFirstFrame() {
      const p = {
        common: { app_id: this.asrAppId },
        business: { language: "zh_cn", domain: "iat", accent: "mandarin", vad_eos: 3000, dwa: "wpgs" },
        data: { status: 0, format: "audio/L16;rate=16000", encoding: "raw", audio: "" }
      };
      if (this.xfWebSocket && this.xfWebSocket.readyState === WebSocket.OPEN) {
        this.xfWebSocket.send(JSON.stringify(p));
      }
    },

    toBase64(b) { let s = '', bytes = new Uint8Array(b.buffer), l = bytes.byteLength; for (let i = 0; i < l; i++) s += String.fromCharCode(bytes[i]); return window.btoa(s); },
    lerp(a, b, n) { return (1 - n) * a + n * b; },

    updateHoverState(x, y) { let el = document.elementFromPoint(x, y); if (el !== this.lastHoveredElement) { if (this.lastHoveredElement) this.dsp(this.lastHoveredElement, ['mouseleave', 'mouseout'], x, y); if (el) this.dsp(el, ['mouseenter', 'mouseover'], x, y); this.lastHoveredElement = el; } else if (el) this.dsp(el, ['mousemove'], x, y); },
    dsp(t, types, x, y) { types.forEach(k => t.dispatchEvent(new MouseEvent(k, { view: window, bubbles: true, clientX: x, clientY: y }))); },
    updateGestureName(g) { const n = { 1: '', 2: '点击', 3: '发送/返回', 4: '握拳', 5: '滚动', 6: '语音发送' }; this.gestureName = n[g] || ''; },

    // ==========================================
    // TTS: 修复版 (使用 MP3 格式 + 浏览器原生解码 + 复用 Context)
    // ==========================================
    // ==========================================
    // TTS: 终极修正版 (确保 iOS 不休眠 + 错误处理)
    // ==========================================
    async startTTS(text) {
      if (!text) return;
      this.stopTTS();
      this.isAiSpeaking = true;

      // 1. 初始化 & 强力唤醒
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!this.ttsAudioCtx) {
        this.ttsAudioCtx = new AC({ sampleRate: 32000 });
      }

      // [关键] 再次 Resume，防止在 await fetch 期间被系统挂起
      if (this.ttsAudioCtx.state === 'suspended') {
        try { await this.ttsAudioCtx.resume(); } catch(e) {}
      }

      this.ttsAbortController = new AbortController();

      try {
        const response = await fetch(gatewayEndpoint(TTS_API_PATH), {
          method: 'POST',
          headers: {
            'Authorization': `Bearer ${API_GATEWAY_TOKEN}`,
            'Content-Type': 'application/json'
          },
          body: JSON.stringify({
            model: TTS_MODEL,
            input: text,
            voice: TTS_VOICE,
            response_format: 'mp3',
            sample_rate: 32000
          }),
          signal: this.ttsAbortController.signal
        });

        if (!response.ok) {
          const errText = await response.text();
          console.error(`TTS API Error (${response.status}):`, errText);
          this.isAiSpeaking = false;
          return; // 遇到错误直接退出，不要抛出异常导致逻辑混乱
        }

        const arrayBuffer = await response.arrayBuffer();

        // [关键] 解码前再次确认 Context 状态
        if (this.ttsAudioCtx.state === 'suspended') {
          await this.ttsAudioCtx.resume();
        }

        const audioBuffer = await this.ttsAudioCtx.decodeAudioData(arrayBuffer);
        this.playAudioBuffer(audioBuffer);

      } catch (err) {
        if (err.name === 'AbortError') {
          console.log('TTS aborted.');
        } else {
          console.error('TTS Fetch Error:', err);
          this.isAiSpeaking = false;
        }
      }
    },

    playAudioBuffer(buffer) {
      if (!this.ttsAudioCtx) return;

      if (this.ttsSource) {
        try { this.ttsSource.stop(); } catch(e) {}
      }

      const source = this.ttsAudioCtx.createBufferSource();
      source.buffer = buffer;
      source.connect(this.ttsAudioCtx.destination);

      source.onended = () => {
        this.isAiSpeaking = false;
        this.ttsSource = null;
      };

      source.start(0);
      this.ttsSource = source;
    },

    stopTTS() {
      if (this.ttsAbortController) {
        this.ttsAbortController.abort();
        this.ttsAbortController = null;
      }
      if (this.ttsSource) {
        try { this.ttsSource.stop(); } catch(e) {}
        this.ttsSource = null;
      }
      this.isAiSpeaking = false;
    }
  }

};
</script>

<style scoped>
/* 样式部分保持一致 */
.hardware-layer { position: absolute; top: 0; left: 0; width: 0; height: 0; z-index: 99999; }
/* --- [请替换整个 .connect-panel-unified 相关 CSS] --- */

/* ============================================ */
/* [核心修改] 统一模组样式：只变色，不移位，不叠加 */
/* ============================================ */
/* ============================================ */
/* [核心修改] 统一模组样式：右下角定位 */
/* ============================================ */
.connect-panel-unified {
  /* 固定定位 */
  position: fixed;

  /* --- 关键修改：放置在右下角 --- */
  /* 如果想要紧贴边缘，可以改为 0px；建议留 10-20px 间隙更美观 */
  bottom: 20px;
  right: 20px;

  z-index: 20001;

  /* 弹性布局 */
  display: flex;
  align-items: center;
  gap: 15px;

  /* 尺寸和边距 */
  padding: 10px 20px;
  border-radius: 30px;

  /* --- 默认状态：蓝色 (未连接) --- */
  background: rgba(0, 20, 40, 0.85);
  border: 1px solid #00F2F8;
  box-shadow: 0 0 15px rgba(0, 242, 248, 0.3);

  /* 动画 */
  transition: background-color 0.3s ease, border-color 0.3s ease, box-shadow 0.3s ease;
}
/* --- 已连接状态：绿色 (通过 JS 添加此 class) --- */
/* 注意：这里只改颜色，绝对不会改变位置或大小 */
.connect-panel-unified.connected {
  background: rgba(20, 50, 30, 0.95) !important; /* 强制变绿 */
  border-color: #00ff7f !important;
  box-shadow: 0 0 20px rgba(0, 255, 127, 0.4) !important;
}

/* 状态指示灯 (保持不变) */
.status-indicator { display: flex; align-items: center; gap: 8px; }
.status-text { color: rgba(255,255,255,0.9); font-size: 13px; font-weight: bold; }
.dot { width: 10px; height: 10px; border-radius: 50%; transition: 0.3s; }
.red-blink { background: #ff3333; animation: pulse-red 1s infinite; box-shadow: 0 0 5px #ff3333; }
.green-glow { background: #00ff00; box-shadow: 0 0 8px #00ff00; }

/* 按钮样式 (保持不变) */
.action-group { display: flex; align-items: center; gap: 10px; }
.action-btn { padding: 6px 14px; border-radius: 15px; font-size: 12px; cursor: pointer; transition: 0.3s; border: 1px solid transparent; font-weight: bold; }
.connect-btn { background: rgba(0, 242, 248, 0.2); border-color: #00F2F8; color: #00F2F8; }
.disconnect-btn { background: rgba(255, 50, 50, 0.2); border-color: #ff3333; color: #ff3333; }
.mode-btn { background: rgba(255, 255, 255, 0.1); color: #ccc; }
.mode-btn:hover { background: rgba(255, 255, 255, 0.2); }
.mini-debug { font-size: 10px; color: rgba(255,255,255,0.2); cursor: pointer; padding-left: 5px; }
.standby-bar { position: fixed; bottom: 0; left: 0; width: 100%; height: 40px; background: linear-gradient(to top, rgba(0, 242, 248, 0.3), transparent); z-index: 20000; display: flex; align-items: center; justify-content: center; gap: 10px; color: #00F2F8; font-size: 14px; letter-spacing: 2px; cursor: pointer; transition: 0.3s; }
.standby-bar:hover { background: linear-gradient(to top, rgba(0, 242, 248, 0.5), transparent); }
.pulse-dot { width: 10px; height: 10px; background: #00F2F8; border-radius: 50%; animation: pulse 1s infinite; }
.pure-voice-layer { position: fixed; top: 0; left: 0; width: 100vw; height: 100vh; z-index: 20000; pointer-events: none; overflow: hidden; background: #050a14; }
.voice-layer-el { pointer-events: auto !important; }
.immersive-bg { position: absolute; width: 100%; height: 100%; top: 0; left: 0; z-index: 0; background: radial-gradient(circle at center, #0a1f35 0%, #02050a 100%); pointer-events: none; }
.tech-grid { position: absolute; width: 200%; height: 200%; top: -50%; left: -50%; background-image: linear-gradient(rgba(0, 242, 248, 0.1) 1px, transparent 1px), linear-gradient(90deg, rgba(0, 242, 248, 0.1) 1px, transparent 1px); background-size: 50px 50px; transform: perspective(500px) rotateX(60deg); animation: grid-move 20s linear infinite; opacity: 0.3; }
.deep-water-glow { position: absolute; bottom: 0; width: 100%; height: 40%; background: linear-gradient(to top, rgba(0, 242, 248, 0.15), transparent); }
.wave-line { position: absolute; bottom: 10%; left: 0; width: 100%; height: 2px; background: rgba(0, 242, 248, 0.3); box-shadow: 0 0 10px rgba(0, 242, 248, 0.5); }
.w1 { animation: wave 5s ease-in-out infinite; }
.w2 { bottom: 15%; opacity: 0.5; animation: wave 7s ease-in-out infinite reverse; }
.w3 { bottom: 20%; opacity: 0.3; animation: wave 10s ease-in-out infinite; }
.exit-l0-btn { position: absolute; top: 30px; left: 30px; z-index: 20; color: rgba(255,255,255,0.3); cursor: pointer; transition: 0.3s; display: flex; align-items: center; gap: 8px; padding: 10px; border-radius: 8px; pointer-events: auto; }
.exit-l0-btn:hover { color: #00F2F8; background: rgba(255,255,255,0.05); }
.exit-l0-btn .icon { font-size: 24px; }
.exit-l0-btn .text { font-size: 14px; letter-spacing: 1px; }
.voice-center-container { position: absolute; top: 50%; left: 50%; transform: translate(-50%, -50%); width: 600px; display: flex; flex-direction: column; align-items: center; z-index: 10; transition: all 0.5s; pointer-events: none; }
.voice-center-container > * { pointer-events: auto; }
.voice-center-container.blur-bg { filter: blur(10px); opacity: 0.3; transform: translate(-50%, -50%) scale(0.9); }
.mode-hint { color: rgba(0, 242, 248, 0.6); font-size: 14px; margin-bottom: 30px; letter-spacing: 2px; text-transform: uppercase; }
.ai-avatar { width: 140px; height: 140px; position: relative; display: flex; align-items: center; justify-content: center; margin-bottom: 40px; cursor: pointer; }
.core-light { width: 80px; height: 80px; background: #00F2F8; border-radius: 50%; box-shadow: 0 0 50px #00F2F8; z-index: 2; transition: 0.3s; }
.outer-ring { position: absolute; width: 100%; height: 100%; border: 2px solid rgba(0, 242, 248, 0.3); border-radius: 50%; border-top-color: transparent; border-bottom-color: transparent; animation: spin 8s linear infinite; }
.pulse-ring { position: absolute; width: 140%; height: 140%; border: 1px solid rgba(0, 242, 248, 0.1); border-radius: 50%; animation: pulse-ring 3s infinite; }
.ai-avatar.listening .core-light { background: #ff3333; box-shadow: 0 0 60px #ff3333; transform: scale(1.1); }
.ai-avatar.speaking .core-light { animation: bounce 0.5s infinite; }
.enter-cockpit-btn { margin-bottom: 20px; padding: 12px 30px; background: rgba(0, 242, 248, 0.15); border: 1px solid #00F2F8; color: #fff; font-size: 16px; border-radius: 30px; cursor: pointer; transition: 0.3s; font-weight: bold; letter-spacing: 1px; box-shadow: 0 0 20px rgba(0, 242, 248, 0.2); pointer-events: auto; }
.enter-cockpit-btn:hover { background: rgba(0, 242, 248, 0.3); transform: scale(1.05); }
.chat-box { width: 100%; background: rgba(10, 25, 50, 0.6); border: 1px solid rgba(0, 242, 248, 0.3); border-radius: 20px; padding: 25px; box-shadow: 0 0 50px rgba(0,0,0,0.5); backdrop-filter: blur(10px); }
.chat-history { height: 250px; overflow-y: auto; margin-bottom: 20px; padding-right: 10px; }
.chat-message { display: flex; gap: 15px; margin-bottom: 20px; animation: slide-up 0.3s ease; }
.chat-message.ai { flex-direction: row; }
.chat-message.user { flex-direction: row-reverse; }
.avatar { font-size: 28px; background: rgba(255,255,255,0.1); width: 40px; height: 40px; border-radius: 50%; display: flex; align-items: center; justify-content: center; }
.content { background: rgba(255,255,255,0.05); padding: 12px 18px; border-radius: 12px; color: #fff; max-width: 80%; font-size: 16px; line-height: 1.5; border: 1px solid rgba(255,255,255,0.1); }
.chat-message.ai .content { border-top-left-radius: 0; border-color: rgba(0, 242, 248, 0.3); color: #00F2F8; }
.chat-message.user .content { border-top-right-radius: 0; background: rgba(0, 242, 248, 0.15); color: white; }
.voice-input-bar { display: flex; align-items: center; gap: 15px; border-top: 1px solid rgba(255,255,255,0.1); padding-top: 15px; }
.mic-icon { color: rgba(255,255,255,0.5); font-size: 14px; display: flex; align-items: center; gap: 5px; cursor: pointer; pointer-events: auto; }
.mic-icon.active { color: #ff3333; animation: pulse 1s infinite; font-weight: bold; }
/* 新增：输入框样式 */
.realtime-text-input {
  flex: 1;
  background: transparent;
  border: none;
  color: #fff;
  font-size: 16px;
  font-style: italic;
  outline: none;
  min-height: 20px;
  caret-color: #00F2F8;
}
.realtime-text-input::placeholder { color: rgba(255,255,255,0.3); font-style: normal; }
.input-tip { font-size: 12px; color: rgba(255,255,255,0.3); }
.app-selector-overlay { position: fixed; top: 0; left: 0; width: 100vw; height: 100vh; background: rgba(0, 0, 0, 0.6); backdrop-filter: blur(5px); display: flex; align-items: center; justify-content: center; z-index: 20002; pointer-events: auto; }
.menu-container { background: rgba(10, 25, 50, 0.9); border: 1px solid rgba(0, 242, 248, 0.6); border-radius: 20px; width: 1000px; padding: 40px; box-shadow: 0 0 100px rgba(0, 242, 248, 0.3); }
.cockpit-header { text-align: center; margin-bottom: 30px; border-bottom: 1px solid rgba(0, 242, 248, 0.2); padding-bottom: 15px; }
.app-title { color: #00F2F8; font-size: 36px; font-weight: bold; letter-spacing: 4px; text-shadow: 0 0 20px rgba(0, 242, 248, 0.5); }
.sub-title { color: rgba(255,255,255,0.5); font-size: 12px; margin-top: 5px; letter-spacing: 2px; text-transform: uppercase; }
.section-label { color: rgba(255,255,255,0.7); font-size: 16px; margin: 20px 0 15px 0; padding-left: 10px; border-left: 4px solid #00F2F8; }
.grid-container { display: grid; grid-template-columns: repeat(4, 1fr); gap: 20px; }
.app-item { height: 100px; background: rgba(255,255,255,0.03); border: 1px solid rgba(255, 255, 255, 0.1); border-radius: 12px; display: flex; flex-direction: column; align-items: center; justify-content: center; cursor: pointer; transition: 0.3s; color: white; }
.app-item:hover { background: rgba(0, 242, 248, 0.2); border-color: #00F2F8; transform: translateY(-5px); box-shadow: 0 5px 20px rgba(0,0,0,0.5); }
.icon { font-size: 32px; margin-bottom: 8px; }
.divider { height: 1px; background: rgba(255,255,255,0.1); margin: 30px 0; }
.ai-container { display: flex; gap: 20px; }
.ai-card { flex: 1; display: flex; align-items: center; gap: 15px; background: rgba(80, 50, 150, 0.2); border: 1px solid rgba(130, 80, 220, 0.4); padding: 20px; border-radius: 12px; cursor: pointer; transition: 0.3s; color: white; }
.ai-card:hover { background: rgba(130, 80, 220, 0.4); border-color: #a080ff; }
.ai-icon { font-size: 28px; }
.bottom-bar { margin-top: 40px; display: flex; justify-content: space-between; align-items: center; border-top: 1px solid rgba(255,255,255,0.1); padding-top: 20px; }
.hint-text { color: rgba(255,255,255,0.4); font-size: 14px; }
.close-system-btn { padding: 10px 30px; background: rgba(255, 50, 50, 0.2); border: 1px solid rgba(255, 50, 50, 0.4); color: #ff9999; border-radius: 30px; cursor: pointer; font-weight: bold; transition: 0.3s; }
.close-system-btn:hover { background: rgba(255, 50, 50, 0.3); color: #fff; }
.virtual-cursor { position: fixed; width: 30px; height: 30px; transform: translate(-50%, -50%); pointer-events: none; z-index: 30000; }
.virtual-cursor.inactive > div { opacity: 0; transition: opacity 0.5s ease; }
.virtual-cursor > div { transition: opacity 0.3s ease; }
.cursor-point { width: 100%; height: 100%; border-radius: 50%; border: 3px solid #00F2F8; background: rgba(0, 242, 248, 0.2); box-shadow: 0 0 20px #00F2F8; }
.cursor-label { position: absolute; top: 35px; left: 35px; background: rgba(0,0,0,0.8); color: #fff; padding: 4px 8px; border-radius: 4px; font-size: 12px; white-space: nowrap; border: 1px solid #00F2F8; }
.clicking .cursor-point { background: rgba(255, 50, 50, 0.8); border-color: #ff3333; transform: scale(0.8); }
.scrolling .cursor-point { border-color: #ffff00; background: rgba(255, 255, 0, 0.3); border-radius: 4px; }
.scroll-icon { position: absolute; top: -25px; width: 100%; text-align: center; font-size: 16px; }
.snapped .cursor-point { border-color: #00ff00; background: rgba(0, 255, 0, 0.4); transform: scale(0.6); }
.action-progress { position: absolute; top: -5px; left: -5px; width: 38px; height: 38px; border-radius: 50%; border: 2px solid rgba(255,255,255,0.2); border-top-color: #00F2F8; animation: spin 0.3s linear forwards; }
@keyframes spin { to { transform: rotate(360deg); } }
@keyframes pulse-ring { 0% { transform: scale(0.8); opacity: 0.8; } 100% { transform: scale(1.5); opacity: 0; } }
@keyframes bounce { 0%, 100% { transform: translateY(0); } 50% { transform: translateY(-5px); } }
@keyframes pulse { 0% { opacity: 0.5; } 50% { opacity: 1; } 100% { opacity: 0.5; } }
@keyframes slide-up { from { opacity: 0; transform: translateY(10px); } to { opacity: 1; transform: translateY(0); } }
@keyframes wave { 0%, 100% { transform: translateY(0); } 50% { transform: translateY(10px); } }
@keyframes grid-move { 0% { transform: perspective(500px) rotateX(60deg) translateY(0); } 100% { transform: perspective(500px) rotateX(60deg) translateY(50px); } }
@keyframes pulse-red { 0% { opacity: 0.5; } 50% { opacity: 1; } 100% { opacity: 0.5; } }
.fade-slow-enter-active, .fade-slow-leave-active { transition: opacity 0.8s; }
.fade-slow-enter, .fade-slow-leave-to { opacity: 0; }
.zoom-enter-active, .zoom-leave-active { transition: all 0.3s cubic-bezier(0.175, 0.885, 0.32, 1.275); }
.zoom-enter, .zoom-leave-to { opacity: 0; transform: scale(0.9); }
.slide-up-enter-active, .slide-up-leave-active { transition: transform 0.5s ease; }
.slide-up-enter, .slide-up-leave-to { transform: translateY(100%); }

/* -- 设备列表 -- */
.device-list {
  position: absolute;
  top: calc(100% + 8px);
  right: 0;
  width: 320px;
  background: rgba(10, 25, 50, 0.95);
  border: 1px solid rgba(0, 242, 248, 0.4);
  border-radius: 12px;
  padding: 8px;
  box-shadow: 0 8px 32px rgba(0, 0, 0, 0.5);
  z-index: 20002;
}

.device-item {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 16px;
  border-radius: 8px;
  cursor: pointer;
  transition: background 0.2s;
}

.device-item:hover {
  background: rgba(0, 242, 248, 0.1);
}

.device-icon { font-size: 24px; }

.device-info {
  display: flex;
  flex-direction: column;
  flex: 1;
}

.device-name {
  color: #00F2F8;
  font-size: 14px;
  font-weight: bold;
}

.device-addr {
  color: rgba(255, 255, 255, 0.4);
  font-size: 12px;
  margin-top: 2px;
}

.device-arrow {
  color: rgba(0, 242, 248, 0.6);
  font-size: 18px;
}

.scan-error {
  position: absolute;
  top: calc(100% + 8px);
  right: 0;
  width: 320px;
  background: rgba(50, 20, 20, 0.95);
  border: 1px solid rgba(255, 80, 80, 0.4);
  border-radius: 12px;
  padding: 12px 16px;
  color: #ff6666;
  font-size: 13px;
  z-index: 20002;
}

/* -- 扫描旋转动画 -- */
.scanning-spinner {
  display: inline-block;
  width: 14px;
  height: 14px;
  border: 2px solid rgba(0, 242, 248, 0.3);
  border-top-color: #00F2F8;
  border-radius: 50%;
  animation: spin 0.8s linear infinite;
  margin-right: 6px;
  vertical-align: middle;
}

.control-osd {
  position: fixed;
  top: 60px;
  left: 50%;
  transform: translateX(-50%);
  background: rgba(0, 0, 0, 0.8);
  color: #00F2F8;
  padding: 8px 20px;
  border-radius: 20px;
  font-size: 14px;
  border: 1px solid rgba(0, 242, 248, 0.4);
  z-index: 30001;
  pointer-events: none;
}
</style>
