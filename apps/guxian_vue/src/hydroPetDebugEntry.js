import Vue from 'vue'
import HydroPetDebugApp from './HydroPetDebugApp.vue'

Vue.config.productionTip = false

new Vue({
  render: (h) => h(HydroPetDebugApp),
}).$mount('#app')
