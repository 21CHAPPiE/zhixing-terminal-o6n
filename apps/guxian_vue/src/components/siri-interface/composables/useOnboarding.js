/**
 * useOnboarding.js
 * 浏览器权限破冰引导态 - M11
 *
 * 解决问题：AudioContext.resume() 和 getUserMedia() 必须在用户手势的
 * 同步调用栈内触发，否则被浏览器静默拒绝。本模块将这一限制压缩为
 * 系统生命周期中唯一一次性的轻量交互（ONBOARDING 态）。
 */

import { ref } from 'vue'

const STORAGE_KEY = 'audio_permission_unlocked'

export function useOnboarding() {
  const isOnboarding = ref(false)
  const isDegraded = ref(false) // 降级模式：用户拒绝权限，仅手势可用

  let audioCtx = null
  let micStream = null
  let resolveOnboard = null

  function _readStorage(key) {
    try {
      return localStorage.getItem(key)
    } catch (e) {
      // 隐私模式/localStorage 不可用：每次都走破冰流程，不影响功能
      console.warn('[Onboarding] localStorage 读取失败，本次会话将始终走破冰流程:', e)
      return null
    }
  }

  function _writeStorage(key, value) {
    try {
      localStorage.setItem(key, value)
    } catch (e) {
      console.warn('[Onboarding] localStorage 写入失败:', e)
    }
  }

  /**
   * 检查并决定是否需要进入 Onboarding 态。
   * 在 DeviceDiscoveryService 连接成功后调用。
   * @returns {Promise<{audioCtx, micStream}|null>}
   */
  async function checkAndStartOnboarding() {
    const recorded = _readStorage(STORAGE_KEY)

    if (recorded === 'true') {
      // 权限记录存在，尝试直接创建 AudioContext（无需用户手势，因为不是首次）
      try {
        audioCtx = new (window.AudioContext || window.webkitAudioContext)()
      } catch (e) {
        console.error('[Onboarding] AudioContext 创建失败:', e)
        await _startOnboarding()
        return audioCtx ? { audioCtx, micStream } : null
      }

      if (audioCtx.state === 'suspended') {
        // 极少数情况：记录存在但 AudioContext 仍挂起，仍需破冰
        console.warn('[Onboarding] 权限记录存在但 AudioContext suspended，触发破冰')
        await _startOnboarding()
      }
      return { audioCtx, micStream }
    } else if (recorded === 'denied') {
      // 用户此前明确拒绝过权限：跳过破冰，直接进入降级模式
      isDegraded.value = true
      return null
    } else {
      // 首次使用，必须破冰
      await _startOnboarding()
      return audioCtx ? { audioCtx, micStream } : null
    }
  }

  function _startOnboarding() {
    isOnboarding.value = true
    return new Promise((resolve) => {
      resolveOnboard = resolve
    })
  }

  /**
   * 由 Orb.vue 的全局 click/touchstart 处理器调用。
   * 必须在用户手势的同步调用栈内被触发（不能经过额外的 await 链或 setTimeout）。
   * @returns {Promise<{audioCtx, micStream}|null>}
   */
  async function handleUserGesture() {
    if (!isOnboarding.value) return null

    try {
      // 关键：以下两行必须在用户手势调用栈内尽量同步执行
      audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)()
      await audioCtx.resume()

      micStream = await navigator.mediaDevices.getUserMedia({
        audio: {
          sampleRate: 48000,
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      })

      // 权限解锁成功
      _writeStorage(STORAGE_KEY, 'true')
      isOnboarding.value = false
      isDegraded.value = false
      resolveOnboard?.()

      console.log('[Onboarding] 权限破冰成功，AudioContext running，麦克风已授权')
      return { audioCtx, micStream }
    } catch (err) {
      console.error('[Onboarding] 权限获取失败:', err)

      if (err && err.name === 'NotAllowedError') {
        console.warn('[Onboarding] 用户拒绝麦克风权限，进入降级模式（仅手势，无语音）')
        _writeStorage(STORAGE_KEY, 'denied')
      } else if (err && err.name === 'TypeError') {
        // 浏览器不支持 getUserMedia
        console.warn('[Onboarding] 浏览器不支持 getUserMedia，进入降级模式')
      }

      // 即使失败也退出 Onboarding 态，避免死循环
      isOnboarding.value = false
      isDegraded.value = true
      resolveOnboard?.()
      return null
    }
  }

  /**
   * 重置权限记录（用于调试或用户主动重置）
   */
  function resetPermission() {
    try {
      localStorage.removeItem(STORAGE_KEY)
    } catch (e) {
      console.warn('[Onboarding] 重置权限记录失败:', e)
    }
    isDegraded.value = false
    console.log('[Onboarding] 权限记录已重置')
  }

  return {
    isOnboarding,
    isDegraded,
    checkAndStartOnboarding,
    handleUserGesture,
    resetPermission,
    getAudioCtx: () => audioCtx,
    getMicStream: () => micStream,
  }
}
