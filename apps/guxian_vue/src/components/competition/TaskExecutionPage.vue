<template>
  <div class="task-overlay" data-testid="task-execution-overlay">
    <section class="task-center">
      <PanelChrome title="任务网络与可信执行" @close="close">
      <header class="task-header">
        <div>
          <div class="eyebrow">TASK MANAGER / DAG / EVIDENCE</div>
          <p>{{ task.rootTaskId }} · Revision {{ task.revision }} · {{ task.taskType }}</p>
        </div>
        <div class="header-actions">
          <label class="task-select-label" for="task-select">任务实例</label>
          <select id="task-select" v-model="selectedTaskKey" data-testid="task-select">
            <option v-for="item in taskOptions" :key="item.key" :value="item.key">{{ item.title }} · {{ item.riskLevel }}</option>
          </select>
          <span class="status-chip" :class="statusClass(task.status)">{{ task.status }}</span>
          <span class="risk-chip" :class="riskClass(task.riskLevel)">{{ task.riskLevel }} RISK</span>
        </div>
      </header>

      <section class="kpi-strip" data-testid="task-kpis">
        <div class="kpi"><span>任务状态</span><strong :class="statusClass(task.status)">{{ task.status }}</strong></div>
        <div class="kpi"><span>进度</span><strong>{{ progress.completed }}/{{ progress.total }} <small>({{ progress.percent }}%)</small></strong></div>
        <div class="kpi"><span>风险节点数</span><strong class="risk-value">{{ riskNodeCount }}</strong></div>
        <div class="kpi"><span>Evidence 数</span><strong>{{ evidence.length }}</strong></div>
        <div class="kpi"><span>Revision 数</span><strong>{{ task.revisions.length }}</strong></div>
      </section>

      <main class="task-body">
        <aside class="context-column">
          <section class="panel-block">
            <div class="panel-title"><h2>任务上下文</h2><span class="source-tag">{{ task.context.dataSource }}</span></div>
            <dl class="context-list">
              <template v-for="item in contextItems">
                <dt :key="item.label + '-dt'">{{ item.label }}</dt>
                <dd :key="item.label + '-dd'">{{ item.value }}</dd>
              </template>
            </dl>
          </section>
          <section class="panel-block">
            <div class="panel-title"><h2>生命周期</h2><span class="revision-mark">R{{ task.revision }}</span></div>
            <div v-for="state in lifecycle" :key="state.key" class="life-row" :class="lifeState(state.key)">
              <span class="life-dot"></span><div><b>{{ state.label }}</b><small>{{ state.key }}</small></div>
            </div>
            <p v-if="task.blockingReason" class="blocking-note"><b>Blocking Reason</b>{{ task.blockingReason }}</p>
          </section>
          <section class="panel-block interfaces-panel">
            <div class="panel-title"><h2>接口清单</h2><span class="source-tag">REAL / DEMO</span></div>
            <div v-for="api in task.interfaces" :key="api.endpoint" class="interface-row"><b>{{ api.name }}</b><code>{{ api.endpoint }}</code><span>{{ api.status }}</span></div>
          </section>
        </aside>

        <section class="dag-column">
          <div class="section-heading"><div><span class="section-kicker">EXECUTION GRAPH</span><h2>DAG 任务执行网络</h2></div><button class="text-button" @click="runTask" :disabled="!canRun">▶ 运行可执行节点</button></div>
          <div class="dag-legend"><span><i class="dot completed"></i>COMPLETED</span><span><i class="dot queued"></i>QUEUED/RUNNING</span><span><i class="dot wait"></i>WAIT_CONFIRM</span><span><i class="dot failed"></i>FAILED</span><span><i class="dot pending"></i>PENDING/SKIPPED</span></div>
          <div class="dag-board" data-testid="task-dag">
            <div class="dag-edges" aria-hidden="true"><div v-for="edge in task.edges" :key="edge.edgeId" class="edge-line"><span></span></div></div>
            <button v-for="(node, index) in task.nodes" :key="node.nodeId" class="dag-node" :class="[statusClass(node.status), {selected: selectedNodeId === node.nodeId}]" :style="nodeStyle(index)" :data-testid="`task-node-${node.nodeId}`" @click="selectNode(node.nodeId)">
              <span class="node-status-dot"></span><strong>{{ node.nodeName }}</strong><small>{{ node.nodeId }} · {{ node.status }}</small><em v-if="node.requireConfirmation">需人工确认</em>
            </button>
          </div>
          <div class="dag-footnote">点击节点查看“做什么 / 为什么是当前状态 / 有什么证据”。失败节点可通过 Correction 生成新的 Revision。</div>
        </section>

        <aside class="detail-column">
          <section class="panel-block node-panel">
            <div class="panel-title"><h2>节点详情</h2><span v-if="selectedNode" class="node-id">{{ selectedNode.nodeId }}</span></div>
            <template v-if="selectedNode">
              <h3>{{ selectedNode.nodeName }}</h3>
              <div class="answer-block"><span>做什么</span><p>{{ selectedNode.purpose }}</p></div>
              <div class="answer-block"><span>为什么是当前状态</span><p :class="{warning: selectedNode.blockingReason}">{{ selectedNode.blockingReason || statusReason(selectedNode) }}</p></div>
              <div class="answer-block"><span>有什么证据</span><div class="evidence-inline"><button v-for="id in selectedNode.evidenceRefs" :key="id" @click="openEvidence(id)">{{ id }}</button><em v-if="!selectedNode.evidenceRefs.length">暂无证据</em></div></div>
              <dl class="node-facts"><dt>Action</dt><dd><code>{{ selectedNode.action }}</code></dd><dt>Risk</dt><dd :class="riskClass(selectedNode.riskLevel)">{{ selectedNode.riskLevel }}</dd><dt>Confirm</dt><dd>{{ selectedNode.requireConfirmation ? 'YES' : 'NO' }}</dd></dl>
              <div v-if="selectedNode.result" class="result-box"><b>执行结果</b><p>{{ selectedNode.result.summary }}</p></div>
            </template>
            <p v-else class="empty-state">请选择一个任务节点</p>
          </section>
          <section class="panel-block revision-panel">
            <div class="panel-title"><h2>Revision 记录</h2><span>{{ task.revision }} 当前版本</span></div>
            <div v-for="revision in task.revisions" :key="revision.revision" class="revision-row" :class="{current: revision.revision === task.revision}"><b>R{{ revision.revision }}</b><span>{{ revision.label }}</span><small>{{ revision.reason }}</small></div>
          </section>
        </aside>
      </main>

      <footer class="control-bar">
        <button class="control-button confirm" :disabled="!canConfirm" @click="confirmTask"><b>人工确认</b><small>WAIT_CONFIRM 节点</small></button>
        <button class="control-button" :disabled="!canCancel" @click="cancelTask"><b>取消任务</b><small>写入审计证据</small></button>
        <button class="control-button" :disabled="!canCorrect" @click="correctTask"><b>Correction</b><small>生成新 Revision</small></button>
        <button class="control-button" :disabled="!canUndo" @click="undoTask"><b>Undo</b><small>仅可逆控制任务</small></button>
        <button class="control-button evidence-button" @click="openEvidenceDrawer"><b>Evidence</b><small>查看全部证据</small></button>
        <span class="control-hint">{{ actionHint }}</span>
      </footer>
      </PanelChrome>
    </section>

    <el-drawer title="Evidence 证据" :visible.sync="evidenceVisible" direction="rtl" size="430px" custom-class="task-evidence-drawer">
      <div class="drawer-body"><div class="evidence-filters"><button v-for="category in evidenceCategories" :key="category" :class="{active: evidenceFilter === category}" @click="evidenceFilter = category">{{ category }}</button></div><article v-for="item in filteredEvidence" :key="item.id" class="evidence-card"><div><b>{{ item.id }}</b><span class="provenance" :class="item.provenance.toLowerCase()">{{ item.provenance }}</span></div><small>{{ item.category }} · {{ item.source }}</small><code>{{ pretty(item.data) }}</code></article></div>
    </el-drawer>
  </div>
</template>

<script>
import { createTaskAdapterRegistry, calculateTaskProgress, calculateRiskNodeCount } from './taskAdapterRegistry.js'
import PanelChrome from '@/components/PanelChrome.vue'

export default {
  name: 'TaskExecutionPage',
  components: { PanelChrome },
  props: { source: { type: String, default: 'global' }, businessContext: { type: Object, default: () => ({}) }, returnPanel: { type: String, default: 'emergency' } },
  data() {
    const registry = createTaskAdapterRegistry(this.businessContext)
    const tasks = registry.listTasks()
    return { registry, taskOptions: tasks, selectedTaskKey: 'forecast-xuefeng', task: registry.loadTask('forecast-xuefeng'), evidence: registry.loadEvidence('forecast-xuefeng'), selectedNodeId: 'fc-04', evidenceVisible: false, evidenceFilter: '全部', running: false, lifecycle: [{ key: 'CREATED', label: '任务创建' }, { key: 'QUEUED', label: '排队中' }, { key: 'RUNNING', label: '执行中' }, { key: 'WAIT_CONFIRM', label: '等待人工确认' }, { key: 'COMPLETED', label: '已完成' }, { key: 'FAILED', label: '执行失败' }, { key: 'CANCELLED', label: '已取消' }] }
  },
  computed: {
    progress() { return calculateTaskProgress(this.task) },
    riskNodeCount() { return calculateRiskNodeCount(this.task) },
    selectedNode() { return this.task.nodes.find(node => node.nodeId === this.selectedNodeId) || this.task.nodes[0] },
    contextItems() { const c = this.task.context || {}; return [{ label: '目标对象', value: c.targetName || c.businessId }, { label: '来源页面', value: c.sourcePage || 'guxian' }, { label: '业务 ID', value: c.businessId || '-' }, { label: '数据来源', value: c.dataSource || 'DEMO' }, { label: '预测/控制参数', value: c.horizonHours ? `${c.horizonHours}h` : (c.requestedOpening || '-') }] },
    evidenceCategories() { return ['全部', ...new Set(this.evidence.map(item => item.category))] },
    filteredEvidence() { return this.evidenceFilter === '全部' ? this.evidence : this.evidence.filter(item => item.category === this.evidenceFilter) },
    canConfirm() { return this.task.status === 'WAIT_CONFIRM' },
    canCancel() { return !['COMPLETED', 'CANCELLED'].includes(this.task.status) },
    canCorrect() { return this.task.status === 'FAILED' || this.task.status === 'WAIT_CONFIRM' || this.task.status === 'COMPLETED' },
    canUndo() { return this.task.status === 'COMPLETED' && !!this.task.reversible },
    canRun() { return !this.running && ['FAILED', 'CANCELLED', 'WAIT_CONFIRM', 'COMPLETED'].indexOf(this.task.status) === -1 },
    actionHint() { if (this.task.status === 'WAIT_CONFIRM') return '高风险动作已阻塞，确认后才会继续。'; if (this.task.status === 'FAILED') return '输入校验失败；Correction 将把任务提升到下一版。'; if (this.task.status === 'COMPLETED') return '任务已完成，Evidence 与 Revision 可追溯。'; return '任务执行由 TaskManager 统一调度。' },
  },
  watch: { selectedTaskKey(key) { this.loadTask(key) } },
  methods: {
    loadTask(key) { this.task = this.registry.loadTask(key); this.evidence = this.registry.loadEvidence(key); this.selectedNodeId = this.task.nodes.find(node => node.status === 'WAIT_CONFIRM' || node.status === 'FAILED')?.nodeId || this.task.nodes[0]?.nodeId; this.evidenceFilter = '全部' },
    refresh(key = this.selectedTaskKey) { this.task = this.registry.loadTask(key); this.evidence = this.registry.loadEvidence(key) },
    async runTask() { this.running = true; try { const executable = this.task.nodes.filter(node => ['PENDING', 'QUEUED'].includes(node.status)); for (const node of executable) { const execution = this.registry.runNode(this.selectedTaskKey, node.nodeId, { delayMs: 420 }); this.refresh(); await execution; this.refresh() } } catch (error) { this.$message && this.$message.warning(error.message) } finally { this.running = false } },
    async confirmTask() { try { await this.registry.confirmTask(this.selectedTaskKey, '值班长 / operator'); this.refresh(); this.$message && this.$message.success('人工确认已记录，任务已继续执行') } catch (error) { this.$message && this.$message.warning(error.message) } },
    cancelTask() { this.registry.cancelTask(this.selectedTaskKey, '操作员取消'); this.refresh(); this.$message && this.$message.info('任务已取消，审计证据已写入') },
    correctTask() { this.registry.correctTask(this.selectedTaskKey, { reason: this.task.status === 'FAILED' ? '补齐输入序列并切换为 24h 预测' : '人工修正任务参数' }); this.refresh(); this.$message && this.$message.success(`已生成 Revision ${this.task.revision}`) },
    undoTask() { try { this.registry.undoTask(this.selectedTaskKey, 'operator'); this.refresh(); this.$message && this.$message.info('可逆动作已撤销') } catch (error) { this.$message && this.$message.warning(error.message) } },
    selectNode(nodeId) { this.selectedNodeId = nodeId },
    openEvidence(id) { this.evidenceFilter = '全部'; this.evidenceVisible = true; this.$nextTick(() => { const card = this.$el.querySelector(`[data-evidence-id="${id}"]`); if (card) card.scrollIntoView() }) },
    openEvidenceDrawer() { this.evidenceVisible = true },
    close() { this.source === 'emergencyPlan' ? this.$emit('return', { panel: this.returnPanel, props: this.businessContext }) : this.$emit('close') },
    pretty(value) { return JSON.stringify(value, null, 2) },
    nodeStyle(index) { const columns = 3; const row = Math.floor(index / columns); const col = index % columns; return { left: `${16 + col * 34}%`, top: `${13 + row * 23}%` } },
    statusClass(status) { return String(status || '').toLowerCase().replace('_', '-') },
    riskClass(risk) { return `risk-${String(risk || 'LOW').toLowerCase()}` },
    statusReason(node) { if (node.status === 'COMPLETED') return '前置条件已满足，节点结果已记录。'; if (node.status === 'PENDING' || node.status === 'SKIPPED') return '等待前置节点完成。'; if (node.status === 'RUNNING') return 'TaskManager 正在执行该节点。'; return '状态由节点生命周期计算。' },
    lifeState(key) { const order = ['CREATED', 'QUEUED', 'RUNNING', 'WAIT_CONFIRM', 'COMPLETED']; const current = this.task.status; if (key === current) return 'active'; if (current === 'FAILED' && key === 'FAILED') return 'active'; if (current === 'CANCELLED' && key === 'CANCELLED') return 'active'; return order.indexOf(key) >= 0 && order.indexOf(current) > order.indexOf(key) ? 'past' : '' },
  },
}
</script>

<style scoped>
.task-overlay{position:fixed;inset:0;z-index:10050;background:rgba(1,10,24,.58);display:flex;align-items:center;justify-content:center;color:#e9f7ff;font-family:"Microsoft YaHei",sans-serif}.task-center{width:96vw;height:92vh;display:flex;flex-direction:column;background:linear-gradient(135deg,rgba(5,20,38,.97),rgba(5,31,48,.94));border:1px solid rgba(82,194,222,.44);border-radius:8px;box-shadow:0 24px 80px rgba(0,0,0,.5);overflow:hidden}.task-header{min-height:78px;padding:16px 22px;display:flex;align-items:center;justify-content:space-between;border-bottom:1px solid rgba(115,196,223,.22)}.eyebrow,.section-kicker{font-size:10px;letter-spacing:1.6px;color:#63d9e6}.task-header h1{margin:5px 0 4px;font-size:25px;font-weight:600}.task-header p{margin:0;color:#8ca9b8;font-size:12px}.header-actions{display:flex;align-items:center;gap:10px}.task-select-label{color:#89a6b5;font-size:12px}.header-actions select,.icon-button,.text-button,.control-button,.evidence-filters button{color:#dffaff;background:rgba(8,38,57,.8);border:1px solid rgba(82,194,222,.42);border-radius:4px}.header-actions select{padding:9px 12px;min-width:255px}.icon-button{width:32px;height:32px;font-size:21px;line-height:1;cursor:pointer}.status-chip,.risk-chip,.source-tag,.revision-mark,.node-id,.provenance{padding:4px 7px;border-radius:3px;font-size:10px;letter-spacing:.5px}.status-chip{border:1px solid currentColor}.risk-chip{border:1px solid currentColor}.kpi-strip{display:grid;grid-template-columns:repeat(5,1fr);gap:1px;background:rgba(99,187,218,.18);border-bottom:1px solid rgba(99,187,218,.2)}.kpi{padding:12px 18px;background:rgba(5,27,45,.82)}.kpi span{display:block;color:#87a5b5;font-size:11px}.kpi strong{display:block;margin-top:5px;font-size:20px}.kpi small{font-size:11px;color:#88a8b8}.task-body{display:grid;grid-template-columns:245px minmax(420px,1fr) 310px;gap:14px;flex:1;min-height:0;padding:14px 18px;overflow:hidden}.context-column,.detail-column,.dag-column{min-width:0;min-height:0;overflow:auto}.panel-block{padding:13px;background:rgba(5,27,45,.72);border:1px solid rgba(86,179,211,.2);border-radius:5px;margin-bottom:12px}.panel-title,.section-heading{display:flex;align-items:center;justify-content:space-between;gap:8px}.panel-title h2,.section-heading h2{margin:0;font-size:15px;font-weight:600;color:#d9f8ff}.source-tag{color:#f2c46c;border:1px solid rgba(242,196,108,.35);white-space:nowrap}.revision-mark{color:#7be6f2;background:rgba(0,190,204,.12)}.context-list{display:grid;grid-template-columns:86px 1fr;gap:8px;margin:14px 0 0;font-size:12px}.context-list dt{color:#7898a9}.context-list dd{margin:0;word-break:break-word}.life-row{display:flex;align-items:center;gap:9px;padding:9px 5px;border-left:2px solid transparent;color:#76909e}.life-row b,.life-row small{display:block}.life-row b{font-size:12px}.life-row small{font-size:9px;color:#66808e;margin-top:2px}.life-row.active{color:#88f4ff;border-left-color:#00e2ef;background:rgba(0,205,222,.1)}.life-row.past{color:#bdd4dc}.life-dot,.dot,.node-status-dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:#607b88}.life-row.active .life-dot{background:#ffb65e}.blocking-note{margin:10px 0 0;padding:8px;border-left:2px solid #ffab51;background:rgba(118,67,20,.24);font-size:11px;color:#ffc878}.blocking-note b{display:block;color:#ffd996;margin-bottom:4px}.interface-row{padding:8px 0;border-bottom:1px solid rgba(98,173,199,.14);font-size:11px}.interface-row:last-child{border-bottom:0}.interface-row b,.interface-row code,.interface-row span{display:block}.interface-row code{color:#75dff0;margin:4px 0;font-size:10px}.interface-row span{color:#e8bd68;font-size:10px}.section-heading{margin:0 2px 7px}.section-heading h2{font-size:18px;margin-top:4px}.text-button{padding:8px 11px;cursor:pointer;font-size:11px}.text-button:disabled,.control-button:disabled{opacity:.35;cursor:not-allowed}.dag-legend{display:flex;gap:10px;flex-wrap:wrap;color:#91aab6;font-size:10px;margin-bottom:8px}.dag-legend span{display:inline-flex;align-items:center;gap:4px}.dag-board{position:relative;height:calc(100% - 74px);min-height:430px;border:1px solid rgba(72,178,210,.23);background:radial-gradient(circle at 50% 30%,rgba(20,95,117,.16),transparent 57%),rgba(1,16,30,.45);overflow:hidden}.dag-node{position:absolute;transform:translate(-50%,-50%);width:30%;min-height:74px;padding:10px;text-align:left;color:#e8fbff;background:rgba(6,39,59,.94);border:1px solid rgba(76,181,211,.45);border-radius:5px;cursor:pointer;z-index:2}.dag-node:hover,.dag-node.selected{border-color:#5deaf4;box-shadow:0 0 0 1px rgba(93,234,244,.35),0 0 16px rgba(34,215,235,.18)}.dag-node strong,.dag-node small,.dag-node em{display:block}.dag-node strong{font-size:12px}.dag-node small{margin-top:6px;color:#92adb8;font-size:9px}.dag-node em{margin-top:5px;color:#ffc26e;font-size:9px;font-style:normal}.node-status-dot{margin-right:5px;background:#55d7a0}.dag-node.wait-confirm{border-color:#ffae54}.dag-node.wait-confirm .node-status-dot{background:#ffae54}.dag-node.failed{border-color:#fa6870}.dag-node.failed .node-status-dot{background:#fa6870}.dag-node.running .node-status-dot,.dag-node.queued .node-status-dot{background:#63b7ff}.dag-node.pending .node-status-dot,.dag-node.skipped .node-status-dot{background:#6b7f89}.dag-edges{position:absolute;inset:0;opacity:.3;background-image:linear-gradient(90deg,transparent 49.8%,rgba(78,191,220,.2) 50%,transparent 50.2%),linear-gradient(0deg,transparent 49.8%,rgba(78,191,220,.13) 50%,transparent 50.2%);background-size:100% 25%,33.33% 100%;z-index:0}.edge-line{position:absolute;left:14%;right:14%;top:22%;height:1px;background:linear-gradient(90deg,transparent,#5bcbd8,transparent);transform:rotate(0deg)}.edge-line:nth-child(2n){top:45%;transform:rotate(9deg)}.edge-line:nth-child(3n){top:68%;transform:rotate(-7deg)}.dag-footnote{margin-top:7px;color:#7696a5;font-size:10px}.node-panel h3{margin:14px 0 12px;font-size:18px;color:#e6fbff}.answer-block{padding:9px 0;border-top:1px solid rgba(91,177,204,.15)}.answer-block>span{display:block;color:#75dce8;font-size:10px;letter-spacing:.5px}.answer-block p{margin:5px 0 0;color:#c1d5dd;font-size:12px;line-height:1.45}.answer-block p.warning{color:#ffc373}.evidence-inline{display:flex;flex-wrap:wrap;gap:5px;margin-top:6px}.evidence-inline button{padding:4px 6px;background:rgba(5,57,70,.7);border:1px solid rgba(84,210,222,.38);border-radius:3px;color:#7de8f1;font-size:9px;cursor:pointer}.evidence-inline em{color:#7894a0;font-size:11px;font-style:normal}.node-facts{display:grid;grid-template-columns:52px 1fr;gap:7px;margin:13px 0 0;font-size:11px}.node-facts dt{color:#7895a1}.node-facts dd{margin:0;word-break:break-word}.node-facts code{color:#86ddea}.result-box{margin-top:12px;padding:9px;background:rgba(0,100,107,.16);border:1px solid rgba(84,210,222,.2)}.result-box b{font-size:10px;color:#73e8ed}.result-box p{margin:5px 0 0;font-size:11px;color:#c5e7ec}.empty-state{color:#7693a0;text-align:center;padding:40px 0;font-size:12px}.revision-panel{max-height:210px;overflow:auto}.revision-panel .panel-title span{font-size:10px;color:#85a5b0}.revision-row{display:grid;grid-template-columns:32px 1fr;gap:1px 8px;padding:8px 4px;border-bottom:1px solid rgba(94,172,197,.12);color:#86a2ad}.revision-row b{grid-row:span 2;color:#6d8996}.revision-row span{font-size:11px}.revision-row small{font-size:10px}.revision-row.current{background:rgba(0,202,216,.1);color:#d8fbff}.revision-row.current b{color:#6de9ef}.control-bar{display:flex;align-items:stretch;gap:8px;padding:12px 18px;border-top:1px solid rgba(91,181,208,.2);background:rgba(2,17,31,.52)}.control-button{width:128px;min-height:56px;padding:8px 10px;text-align:left;cursor:pointer}.control-button b,.control-button small{display:block}.control-button b{font-size:12px}.control-button small{margin-top:6px;color:#83a4b0;font-size:10px}.control-button.confirm{border-color:#ffad54;background:rgba(116,64,20,.36)}.control-button.evidence-button{border-color:#66d9ea}.control-hint{align-self:center;margin-left:auto;color:#8da8b4;font-size:11px;max-width:360px;text-align:right}.risk-high{color:#ffb25d}.risk-medium{color:#f2c46c}.risk-low,.completed{color:#63e1a2}.queued,.running{color:#63b9ff}.wait-confirm{color:#ffbd6a}.failed{color:#ff6971}.cancelled,.skipped,.pending{color:#8797a1}.provenance{margin-left:8px}.provenance.real{color:#70e3a0;border:1px solid rgba(112,227,160,.4)}.provenance.demo{color:#f4c56d;border:1px solid rgba(244,197,109,.4)}.drawer-body{padding:0 18px 20px}.evidence-filters{display:flex;gap:5px;flex-wrap:wrap;margin-bottom:12px}.evidence-filters button{padding:5px 7px;font-size:10px;cursor:pointer}.evidence-filters button.active{border-color:#68e6ee;color:#83f7ff;background:rgba(0,179,193,.18)}.evidence-card{padding:10px 0;border-bottom:1px solid rgba(108,177,201,.2)}.evidence-card b{font-size:11px;color:#c7f9ff}.evidence-card small{display:block;color:#7d9aa5;font-size:10px;margin:6px 0}.evidence-card code{display:block;white-space:pre-wrap;color:#b5dce5;font-size:10px;line-height:1.4}@media(max-width:1200px){.task-body{grid-template-columns:210px minmax(360px,1fr) 270px}.header-actions .task-select-label{display:none}.header-actions select{min-width:190px}.control-button{width:112px}}@media(max-width:900px){.task-center{width:100vw;height:100vh;border-radius:0}.task-body{grid-template-columns:1fr;overflow:auto}.context-column,.detail-column{overflow:visible}.dag-board{height:470px}.kpi-strip{grid-template-columns:repeat(5,minmax(100px,1fr));overflow:auto}.control-bar{overflow:auto}.control-hint{display:none}}
</style>
