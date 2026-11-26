import { getActiveScenarioInfo } from '@/services/emergencyMapData.js'
import { FALLBACK_SCENARIO, FALLBACK_SHEET } from '@/services/emergencyService.js'

const now = '2026-08-18 15:30:00'

export function createEmergencyPlanTaskAdapter(context = {}) {
  const scenario = getActiveScenarioInfo ? getActiveScenarioInfo() : {}
  const planName = context.planName || context.recommendedPlan || `${scenario.name || '当前场景'}防汛应急联动方案`
  const highRisk = context.riskLevel === 'HIGH' || context.mode === 'high'
  const businessId = context.businessId || context.planId || 'EMERGENCY-PLAN-DEMO'
  const taskId = context.taskId || `task-emergency-${highRisk ? '002' : '001'}`
  const sheet = { ...FALLBACK_SHEET, ...(context.sheet || {}) }
  const scenarioData = { ...FALLBACK_SCENARIO, ...(context.scenarioData || {}) }
  const firstRisk = (sheet.risk_objects || [])[0] || {}
  const firstRoute = (sheet.evacuation_routes || [])[0] || {}
  const firstShelter = (sheet.shelters || [])[0] || {}
  const firstTeam = (sheet.teams || [])[0] || {}
  const makeResult = (index, name) => {
    const waiting = highRisk && index === 5
    const results = [
      { summary: `${name}已完成`, detail: `解析意图：${highRisk ? '模拟启动应急联动' : '查看当前应急预案'}；置信度 0.96；识别预案“${planName}”和场景“${scenario.name || '当前场景'}”`, facts: [{ label: '输入来源', value: '应急预案页面' }, { label: '意图模型', value: 'intent-classifier-v3（演示）' }, { label: '识别实体', value: `${planName} · ${scenario.name || '当前场景'}` }] },
      { summary: `${name}已完成`, detail: `已解析 ${scenarioData.scenario_name || scenario.name || '应急场景'}，绑定业务 ID ${businessId}`, facts: [{ label: '风险等级', value: highRisk ? 'HIGH · 需确认' : 'LOW · 自动执行' }, { label: '预警窗口', value: `${scenarioData.metrics && scenarioData.metrics.warning_window_min || '演示'} 分钟` }, { label: '影响对象', value: `${scenarioData.metrics && scenarioData.metrics.impacted_count || (sheet.risk_objects || []).length} 类` }] },
      { summary: `${name}已完成`, detail: `识别 ${firstRisk.name || '沿河重点风险对象'}，优先级 ${firstRisk.priority || '第一序列'}，影响人数 ${firstRisk.people || '演示'} 人`, facts: [{ label: '风险对象', value: firstRisk.name || '沿河重点区域' }, { label: '风险类型', value: firstRisk.type || '洪水影响' }, { label: '超警幅度', value: firstRisk.exceedance_m ? `${firstRisk.exceedance_m} m` : '演示数据' }] },
      { summary: `${name}已完成`, detail: `已核验 ${sheet.trigger_conditions && sheet.trigger_conditions.length || 0} 条触发条件，当前采用${highRisk ? '高风险人工确认' : '低风险查看'}路径`, facts: (sheet.trigger_conditions || []).slice(0, 2).map(item => ({ label: item.level, value: item.rule })) },
      { summary: `${name}已完成`, detail: `已加载预案“${sheet.plan_name || planName}”，包含 ${(sheet.actions || []).length} 项处置动作、${(sheet.teams || []).length} 支队伍`, facts: [{ label: '处置单', value: sheet.sheet_id || businessId }, { label: '首项动作', value: (sheet.actions || [])[0] || '演示数据' }, { label: '责任队伍', value: firstTeam.name || '物资保障组' }] },
      { summary: waiting ? '等待人工确认' : `${name}已完成`, detail: waiting ? `高风险动作需要操作员确认：${(sheet.actions || [])[0] || '启动应急联动'}` : '操作员已确认预案执行边界，确认记录已写入 Evidence', facts: [{ label: '确认人', value: '古贤枢纽防汛值班长（演示）' }, { label: '确认范围', value: '预案动作与风险对象' }] },
      { summary: `${name}已完成`, detail: `已生成页面执行动作：${(sheet.actions || [])[0] || '启动应急会商'}；首个转移对象为 ${firstRisk.name || '重点风险区'}`, facts: [{ label: '路线', value: firstRoute.name || '应急转移路线（演示）' }, { label: '避险点', value: firstShelter.name || '一级避险点（演示）' }, { label: '预计步行', value: firstRoute.walk_minutes ? `${firstRoute.walk_minutes} 分钟` : '演示数据' }] },
      { summary: `${name}已完成`, detail: `已归档业务快照、页面状态和动作日志，共关联 ${Math.max(1, (sheet.actions || []).length)} 类业务证据`, facts: [{ label: '证据类型', value: 'business_snapshot · page_state · action_log' }, { label: '数据来源', value: '应急处置单 / GIS 场景' }] },
      { summary: `${name}已完成`, detail: `任务状态已反馈为 ${highRisk ? 'WAIT_CONFIRM' : 'COMPLETED'}，预案 Revision ${highRisk ? 2 : 1}`, facts: [{ label: '任务 ID', value: taskId }, { label: '预案状态', value: sheet.status || 'draft' }, { label: '反馈渠道', value: '任务网络与证据 Overlay' }] },
    ]
    const result = results[index]
    return result ? { ...result, summary: `${result.summary} · ${result.detail}` } : result
  }
  const nodes = [
    ['01', '用户意图解析', 'intent.parse'],
    ['02', '应急场景 Context', 'context.resolve'],
    ['03', '风险事件识别', 'risk.identify'],
    ['04', '预案条件核验', 'plan.validate'],
    ['05', '预案生成/加载', 'plan.load'],
    ['06', '人工审核确认', 'operator.confirm'],
    ['07', '预案页面执行', 'plan.execute'],
    ['08', '证据归档', 'evidence.archive'],
    ['09', '状态反馈', 'status.feedback'],
  ].map(([id, name, action], index) => {
    const completed = highRisk ? index < 5 : true
    const waiting = highRisk && index === 5
    return {
      nodeId: `em-${id}`,
      nodeName: name,
      action,
      status: waiting ? 'WAIT_CONFIRM' : (completed ? 'COMPLETED' : 'PENDING'),
      riskLevel: highRisk && index >= 5 ? 'HIGH' : (highRisk ? 'MEDIUM' : 'LOW'),
      requireConfirmation: highRisk && index === 5,
      parentTaskId: index === 0 ? null : `em-${String(index).padStart(2, '0')}`,
      input: index === 0 ? { source: '应急预案页面', intent: highRisk ? '模拟启动应急联动' : '查看当前应急预案' } : { fromNode: `em-${String(index).padStart(2, '0')}` },
      result: waiting ? makeResult(index, name) : {
        accepted: true,
        summary: index === 0
          ? `${name}已完成 · 解析意图：${highRisk ? '模拟启动应急联动' : '查看当前应急预案'} · 置信度 0.96 · 已识别预案与场景实体`
          : `${name}已完成 · 已通过演示规则校验并写入任务证据`,
        detail: [
          { label: '解析意图', value: highRisk ? '模拟启动应急联动' : '查看当前应急预案', tone: 'accent' },
          { label: '置信度', value: index === 0 ? '0.96 · 高' : '规则匹配通过', tone: 'success' },
          { label: '识别实体', value: `${planName} / ${scenario.name || '当前场景'}`, tone: 'neutral' },
        ][index] || { label: '处理结果', value: `${name}通过演示规则校验`, tone: 'success' },
        facts: index === 0
          ? [{ label: '输入来源', value: '应急预案页面' }, { label: '调用模型', value: 'intent-classifier-v3 · 演示' }, { label: '下一步', value: '解析应急场景 Context' }]
          : [{ label: '处理状态', value: '已完成' }, { label: '记录时间', value: now }, { label: '证据状态', value: '已关联' }],
        ...makeResult(index, name),
      },
      evidenceRefs: [`EV-${['INPUT', 'CONTEXT', 'RISK', 'PLAN', 'PLAN', 'CONFIRM', 'ACTION', 'UI', 'UI'][index]}-001`],
    }
  })
  const evidence = [
    { id: 'EV-CONTEXT-001', type: 'context_snapshot', source: 'emergencyManagement.vue', nodeId: 'em-02', data: { businessId, planName, scenario: scenario.name || '当前场景', region: context.region || '演示数据' }, mock: true },
    { id: 'EV-INPUT-001', type: 'user_input', source: 'operator', nodeId: 'em-01', data: { intent: highRisk ? '模拟启动应急联动' : '查看当前应急预案' }, mock: true },
    { id: 'EV-RISK-001', type: 'model_result', source: '演示规则结果', nodeId: 'em-03', data: { riskLevel: highRisk ? 'HIGH' : 'LOW', rule: highRisk ? '启用动作需人工确认' : '只读查看无需确认' }, mock: true },
    { id: 'EV-PLAN-001', type: 'business_snapshot', source: 'emergencyManagement.vue', nodeId: 'em-05', data: { planId: businessId, planName, revision: 1, status: context.planStatus || '演示数据', actions: context.actions || [] }, mock: true },
    { id: 'EV-CONFIRM-001', type: 'operator_confirm', source: 'operator', nodeId: 'em-06', data: { status: '待人工确认' }, mock: true },
    { id: 'EV-ACTION-001', type: 'action_log', source: 'TaskExecutionOverlay', nodeId: 'em-07', data: { action: 'plan.execute', status: '演示数据' }, mock: true },
    { id: 'EV-UI-001', type: 'page_state', source: 'emergencyManagement.vue', nodeId: 'em-08', data: { route: 'guxian', panel: 'emergency' }, mock: true },
  ].map(item => ({ ...item, taskId, timestamp: now }))
  return {
    source: 'emergencyPlan', businessContext: { sourcePage: '应急预案', businessId, planId: businessId, planName, scenario: scenario.name || '当前场景', region: context.region || '演示数据', revision: highRisk ? 2 : 1, riskLevel: highRisk ? 'HIGH' : 'LOW', openedAt: now, ...context },
    taskData: { taskId, revision: highRisk ? 2 : 1, status: highRisk ? 'WAIT_CONFIRM' : 'COMPLETED', riskLevel: highRisk ? 'HIGH' : 'LOW', requireConfirmation: highRisk, nodes },
    evidenceData: evidence,
    actions: { confirmation: highRisk, cancel: false, correction: true, undo: !highRisk, evidence: true },
  }
}
