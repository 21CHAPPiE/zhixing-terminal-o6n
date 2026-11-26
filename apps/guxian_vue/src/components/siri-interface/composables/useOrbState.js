import { ref, computed, watch } from 'vue'

export const OrbState = {
  IDLE: 'idle',
  LISTENING: 'listening',
  THINKING: 'thinking',
  SPEAKING: 'speaking',
  ERROR: 'error',
  DISABLED: 'disabled'
}

export function useOrbState(initialState = OrbState.IDLE) {
  const currentState = ref(initialState)
  const previousState = ref(null)
  const stateHistory = ref([])
  const audioLevel = ref(0)
  const isAnimating = ref(false)

  const isIdle = computed(() => currentState.value === OrbState.IDLE)
  const isListening = computed(() => currentState.value === OrbState.LISTENING)
  const isThinking = computed(() => currentState.value === OrbState.THINKING)
  const isSpeaking = computed(() => currentState.value === OrbState.SPEAKING)
  const isError = computed(() => currentState.value === OrbState.ERROR)
  const isDisabled = computed(() => currentState.value === OrbState.DISABLED)
  const isActive = computed(() =>
    [OrbState.LISTENING, OrbState.THINKING, OrbState.SPEAKING].includes(currentState.value)
  )

  const orbColor = computed(() => {
    const colors = {
      [OrbState.IDLE]: { primary: '#4A90E2', secondary: '#7B68EE', glow: 'rgba(74, 144, 226, 0.3)' },
      [OrbState.LISTENING]: { primary: '#00D4FF', secondary: '#0099CC', glow: 'rgba(0, 212, 255, 0.5)' },
      [OrbState.THINKING]: { primary: '#9B59B6', secondary: '#6C3483', glow: 'rgba(155, 89, 182, 0.5)' },
      [OrbState.SPEAKING]: { primary: '#2ECC71', secondary: '#27AE60', glow: 'rgba(46, 204, 113, 0.5)' },
      [OrbState.ERROR]: { primary: '#E74C3C', secondary: '#C0392B', glow: 'rgba(231, 76, 60, 0.5)' },
      [OrbState.DISABLED]: { primary: '#95A5A6', secondary: '#7F8C8D', glow: 'rgba(149, 165, 166, 0.2)' }
    }
    return colors[currentState.value] || colors[OrbState.IDLE]
  })

  const animationConfig = computed(() => {
    const configs = {
      [OrbState.IDLE]: { scale: 1, pulseSpeed: 3, pulseIntensity: 0.05, rotateSpeed: 8 },
      [OrbState.LISTENING]: { scale: 1.1, pulseSpeed: 0.5, pulseIntensity: 0.15 + audioLevel.value * 0.2, rotateSpeed: 3 },
      [OrbState.THINKING]: { scale: 1.05, pulseSpeed: 1.5, pulseIntensity: 0.1, rotateSpeed: 1 },
      [OrbState.SPEAKING]: { scale: 1.08, pulseSpeed: 0.8, pulseIntensity: 0.12 + audioLevel.value * 0.15, rotateSpeed: 4 },
      [OrbState.ERROR]: { scale: 1, pulseSpeed: 0.3, pulseIntensity: 0.2, rotateSpeed: 0 },
      [OrbState.DISABLED]: { scale: 0.9, pulseSpeed: 5, pulseIntensity: 0.02, rotateSpeed: 15 }
    }
    return configs[currentState.value] || configs[OrbState.IDLE]
  })

  function setState(newState) {
    if (!Object.values(OrbState).includes(newState)) {
      console.warn(`Invalid orb state: ${newState}`)
      return false
    }
    if (currentState.value === OrbState.DISABLED && newState !== OrbState.IDLE) {
      return false
    }
    previousState.value = currentState.value
    stateHistory.value.push({ state: currentState.value, timestamp: Date.now() })
    if (stateHistory.value.length > 20) stateHistory.value.shift()
    currentState.value = newState
    return true
  }

  function setAudioLevel(level) {
    audioLevel.value = Math.max(0, Math.min(1, level))
  }

  function reset() {
    setState(OrbState.IDLE)
    audioLevel.value = 0
  }

  watch(currentState, (newState, oldState) => {
    isAnimating.value = true
    setTimeout(() => { isAnimating.value = false }, 500)
  })

  return {
    currentState,
    previousState,
    stateHistory,
    audioLevel,
    isAnimating,
    isIdle,
    isListening,
    isThinking,
    isSpeaking,
    isError,
    isDisabled,
    isActive,
    orbColor,
    animationConfig,
    setState,
    setAudioLevel,
    reset,
    OrbState
  }
}
