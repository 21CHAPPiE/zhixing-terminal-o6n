import Vue from 'vue'
import TerminalApp from './TerminalApp.vue'

Vue.config.productionTip = false

// Touch kiosk: no long-press context menu, no pinch / ctrl+wheel page zoom.
if (typeof window !== 'undefined') {
  window.addEventListener('contextmenu', event => event.preventDefault())
  window.addEventListener('gesturestart', event => event.preventDefault())
  window.addEventListener('touchmove', event => { if (event.touches && event.touches.length > 1) event.preventDefault() }, { passive: false })
  window.addEventListener('wheel', event => { if (event.ctrlKey) event.preventDefault() }, { passive: false })
}

new Vue({
  render: h => h(TerminalApp),
}).$mount('#app')
