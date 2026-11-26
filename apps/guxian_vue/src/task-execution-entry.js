/**
 * 独立入口：任务可解释与可控执行页面
 * 
 * 用于 PPT 截图和独立演示，不影响主应用 (main.js)。
 * 使用方式：通过 vue.task-execution.config.js 构建，或直接修改 main.js 临时切换。
 */
import Vue from 'vue'
import ElementUI from 'element-ui'
import 'element-ui/lib/theme-chalk/index.css'
import TaskExecutionPage from './components/competition/TaskExecutionPage.vue'

Vue.config.productionTip = false
Vue.use(ElementUI)

new Vue({
  render: h => h(TaskExecutionPage),
}).$mount('#app')
