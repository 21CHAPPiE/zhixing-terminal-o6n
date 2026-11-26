/**
 * 任务可解释与可控执行 (Task Explainable / Controllable Execution) 演示 Mock 数据
 * 
 * 适用于水利枢纽多模态智能协同交互系统中的任务全生命周期管理、DAG 执行流可视化、
 * 高低风险决策、人工确认拦截与全流程证据追溯。
 */

/**
 * 任务场景定义 (高低风险对比场景)
 */
export const TASK_SCENARIOS = {
  // 低风险场景：G-05 闸门运行状态查询
  query: {
    rootTaskId: 'task-20260818-001',
    parentTaskId: null,
    revision: 1,
    status: 'COMPLETED',
    action: 'gate.query',
    currentLifecycle: 'COMPLETED',
    parameters: { targetId: 'G-05', operation: 'query_status' },
    result: { gateOpening: '0.8m', waterLevel: '12.3m', flowRate: '3.2m³/s', runningStatus: '正常' },
    evidenceRefs: ['ev-001', 'ev-002'],
    riskLevel: 'low',
    requireConfirmation: false,
    createdAt: '2026-08-18 14:30:00',
    updatedAt: '2026-08-18 14:30:12'
  },
  // 高风险场景：G-05 闸门开度调整（涉及下游防洪安全，需人工确认）
  adjust: {
    rootTaskId: 'task-20260818-002',
    parentTaskId: null,
    revision: 2,
    status: 'WAIT_CONFIRM',
    action: 'gate.adjust',
    currentLifecycle: 'WAIT_CONFIRM',
    parameters: { targetId: 'G-05', targetOpening: '1.2m', reason: '下游防洪调度' },
    result: null,
    evidenceRefs: ['ev-003', 'ev-004', 'ev-005'],
    riskLevel: 'high',
    requireConfirmation: true,
    createdAt: '2026-08-18 15:20:00',
    updatedAt: '2026-08-18 15:22:30'
  }
};

/**
 * 任务生命周期状态定义
 */
export const LIFECYCLE_STATES = [
  { key: 'CREATED', label: '任务创建', icon: '📋', description: '任务已创建，等待系统处理' },
  { key: 'WAIT_CONFIRM', label: '等待人工确认', icon: '🛡️', description: '高风险操作，需人工审核确认后执行' },
  { key: 'RUNNING', label: '执行中', icon: '⚙️', description: '任务正在执行，系统调度处理中' },
  { key: 'COMPLETED', label: '已完成', icon: '✅', description: '任务执行完成，结果已记录' },
  { key: 'FAILED', label: '执行失败', icon: '❌', description: '任务执行异常，已记录错误信息' },
  { key: 'CANCELLED', label: '已取消', icon: '🚫', description: '任务已被人工取消或系统终止' }
];

/**
 * DAG 任务执行节点分解
 */
export const DAG_NODES = {
  // 低风险闸门状态查询 DAG 节点 (已全部执行完成)
  query: [
    {
      nodeId: 'node-1',
      nodeName: '意图解析',
      status: 'COMPLETED',
      action: 'intent.parse',
      riskLevel: 'low',
      requireConfirmation: false,
      parentTaskId: null,
      operator: 'system',
      parameters: { rawInput: '查看 G-05 闸门运行状态', model: 'intent-classifier-v3' },
      result: { intent: 'gate.query', confidence: 0.96, entities: [{ type: 'gate_id', value: 'G-05' }] },
      evidenceRefs: ['ev-001'],
      createdAt: '2026-08-18 14:30:00',
      updatedAt: '2026-08-18 14:30:01'
    },
    {
      nodeId: 'node-2',
      nodeName: '页面上下文',
      status: 'COMPLETED',
      action: 'context.resolve',
      riskLevel: 'low',
      requireConfirmation: false,
      parentTaskId: 'node-1',
      operator: 'system',
      parameters: { currentPage: 'gate-monitoring', sessionId: 'sess-0818-001' },
      result: { resolvedContext: 'gate-monitoring', availableObjects: ['G-01', 'G-02', 'G-03', 'G-04', 'G-05'] },
      evidenceRefs: [],
      createdAt: '2026-08-18 14:30:01',
      updatedAt: '2026-08-18 14:30:02'
    },
    {
      nodeId: 'node-3',
      nodeName: '对象定位',
      status: 'COMPLETED',
      action: 'object.locate',
      riskLevel: 'low',
      requireConfirmation: false,
      parentTaskId: 'node-2',
      operator: 'system',
      parameters: { targetId: 'G-05', locationType: 'exact_match' },
      result: { found: true, objectType: 'sluice_gate', displayName: 'G-05 主干渠闸门', coordinates: [119.234, 30.567] },
      evidenceRefs: ['ev-002'],
      createdAt: '2026-08-18 14:30:02',
      updatedAt: '2026-08-18 14:30:03'
    },
    {
      nodeId: 'node-4',
      nodeName: '风险判断',
      status: 'COMPLETED',
      action: 'risk.evaluate',
      riskLevel: 'low',
      requireConfirmation: false,
      parentTaskId: 'node-3',
      operator: 'system',
      parameters: { operationType: 'query', targetId: 'G-05' },
      result: { riskLevel: 'low', riskScore: 0.1, requireConfirmation: false, reason: '仅查询操作，无风险' },
      evidenceRefs: [],
      createdAt: '2026-08-18 14:30:03',
      updatedAt: '2026-08-18 14:30:03'
    },
    {
      nodeId: 'node-5',
      nodeName: '任务确认',
      status: 'COMPLETED',
      action: 'confirm.auto_skip',
      riskLevel: 'low',
      requireConfirmation: false,
      parentTaskId: 'node-4',
      operator: 'system',
      parameters: { autoSkip: true, reason: '低风险查询操作，自动跳过确认' },
      result: { confirmed: true, method: 'auto_skip' },
      evidenceRefs: [],
      createdAt: '2026-08-18 14:30:03',
      updatedAt: '2026-08-18 14:30:04'
    },
    {
      nodeId: 'node-6',
      nodeName: '场景执行',
      status: 'COMPLETED',
      action: 'scene.execute',
      riskLevel: 'low',
      requireConfirmation: false,
      parentTaskId: 'node-5',
      operator: 'system',
      parameters: { actionType: 'page_navigate', targetId: 'G-05', displayMode: 'highlight_and_detail' },
      result: { success: true, pageNavigated: true, detailPanelOpened: true },
      evidenceRefs: ['ev-002'],
      createdAt: '2026-08-18 14:30:04',
      updatedAt: '2026-08-18 14:30:08'
    },
    {
      nodeId: 'node-7',
      nodeName: '证据记录',
      status: 'COMPLETED',
      action: 'evidence.record',
      riskLevel: 'low',
      requireConfirmation: false,
      parentTaskId: 'node-5',
      operator: 'system',
      parameters: { evidenceTypes: ['page_snapshot', 'api_result'] },
      result: { recordedCount: 2, evidenceIds: ['ev-001', 'ev-002'] },
      evidenceRefs: ['ev-001', 'ev-002'],
      createdAt: '2026-08-18 14:30:04',
      updatedAt: '2026-08-18 14:30:09'
    },
    {
      nodeId: 'node-8',
      nodeName: '状态反馈',
      status: 'COMPLETED',
      action: 'status.feedback',
      riskLevel: 'low',
      requireConfirmation: false,
      parentTaskId: 'node-6, node-7',
      operator: 'system',
      parameters: { feedbackType: 'completion_summary' },
      result: { summary: 'G-05 闸门状态查询完成', duration: '12s', nodeCount: 8 },
      evidenceRefs: [],
      createdAt: '2026-08-18 14:30:09',
      updatedAt: '2026-08-18 14:30:12'
    }
  ],

  // 高风险闸门开度调整 DAG 节点 (暂停在任务确认节点等待人工审核)
  adjust: [
    {
      nodeId: 'node-1',
      nodeName: '意图解析',
      status: 'COMPLETED',
      action: 'intent.parse',
      riskLevel: 'low',
      requireConfirmation: false,
      parentTaskId: null,
      operator: 'system',
      parameters: { rawInput: '将 G-05 闸门开度调整为 1.2m', model: 'intent-classifier-v3' },
      result: { intent: 'gate.adjust', confidence: 0.95, entities: [{ type: 'gate_id', value: 'G-05' }, { type: 'opening', value: '1.2m' }] },
      evidenceRefs: ['ev-003'],
      createdAt: '2026-08-18 15:20:00',
      updatedAt: '2026-08-18 15:20:01'
    },
    {
      nodeId: 'node-2',
      nodeName: '页面上下文',
      status: 'COMPLETED',
      action: 'context.resolve',
      riskLevel: 'low',
      requireConfirmation: false,
      parentTaskId: 'node-1',
      operator: 'system',
      parameters: { currentPage: 'gate-control', sessionId: 'sess-0818-002' },
      result: { resolvedContext: 'gate-control', availableObjects: ['G-01', 'G-02', 'G-03', 'G-04', 'G-05'] },
      evidenceRefs: [],
      createdAt: '2026-08-18 15:20:01',
      updatedAt: '2026-08-18 15:20:02'
    },
    {
      nodeId: 'node-3',
      nodeName: '对象定位',
      status: 'COMPLETED',
      action: 'object.locate',
      riskLevel: 'low',
      requireConfirmation: false,
      parentTaskId: 'node-2',
      operator: 'system',
      parameters: { targetId: 'G-05', locationType: 'exact_match' },
      result: { found: true, objectType: 'sluice_gate', displayName: 'G-05 主干渠闸门', coordinates: [119.234, 30.567] },
      evidenceRefs: [],
      createdAt: '2026-08-18 15:20:02',
      updatedAt: '2026-08-18 15:20:03'
    },
    {
      nodeId: 'node-4',
      nodeName: '风险判断',
      status: 'COMPLETED',
      action: 'risk.evaluate',
      riskLevel: 'high',
      requireConfirmation: true,
      parentTaskId: 'node-3',
      operator: 'system',
      parameters: { operationType: 'adjust', targetId: 'G-05', targetOpening: '1.2m' },
      result: { riskLevel: 'high', riskScore: 0.87, requireConfirmation: true, reason: '闸门开度调整涉及下游水位安全，需人工确认' },
      evidenceRefs: ['ev-003'],
      createdAt: '2026-08-18 15:20:03',
      updatedAt: '2026-08-18 15:21:00'
    },
    {
      nodeId: 'node-5',
      nodeName: '任务确认',
      status: 'RUNNING',
      action: 'confirm.require_human',
      riskLevel: 'high',
      requireConfirmation: true,
      parentTaskId: 'node-4',
      operator: 'human',
      comment: '等待操作员审核确认',
      parameters: { confirmationType: 'manual_audit', targetOpening: '1.2m', reason: '下游防洪调度' },
      result: null,
      evidenceRefs: ['ev-004', 'ev-005'],
      createdAt: '2026-08-18 15:21:00',
      updatedAt: '2026-08-18 15:22:30'
    },
    {
      nodeId: 'node-6',
      nodeName: '场景执行',
      status: 'PENDING',
      action: 'gate.adjust_opening',
      riskLevel: 'high',
      requireConfirmation: false,
      parentTaskId: 'node-5',
      operator: 'system',
      parameters: { actionType: 'execute_control', targetId: 'G-05', targetOpening: '1.2m', duration: '45s' },
      result: null,
      evidenceRefs: [],
      createdAt: '2026-08-18 15:22:30',
      updatedAt: '2026-08-18 15:22:30'
    },
    {
      nodeId: 'node-7',
      nodeName: '证据记录',
      status: 'PENDING',
      action: 'evidence.record',
      riskLevel: 'low',
      requireConfirmation: false,
      parentTaskId: 'node-5',
      operator: 'system',
      parameters: { evidenceTypes: ['control_log', 'telemetry_snapshot'] },
      result: null,
      evidenceRefs: [],
      createdAt: '2026-08-18 15:22:30',
      updatedAt: '2026-08-18 15:22:30'
    },
    {
      nodeId: 'node-8',
      nodeName: '状态反馈',
      status: 'PENDING',
      action: 'status.feedback',
      riskLevel: 'low',
      requireConfirmation: false,
      parentTaskId: 'node-6, node-7',
      operator: 'system',
      parameters: { feedbackType: 'execution_result_notification' },
      result: null,
      evidenceRefs: [],
      createdAt: '2026-08-18 15:22:30',
      updatedAt: '2026-08-18 15:22:30'
    }
  ]
};

/**
 * 证据追溯列表
 */
export const EVIDENCE_LIST = [
  {
    evidenceId: 'ev-001',
    type: 'api_result',
    title: '意图解析结果记录',
    time: '2026-08-18 14:30:01',
    description: '系统对用户输入进行意图识别，结果: gate.query, 置信度: 0.96'
  },
  {
    evidenceId: 'ev-002',
    type: 'snapshot',
    title: '页面快照 - G-05闸门详情',
    time: '2026-08-18 14:30:08',
    refPath: '/snapshots/gate-g05-20260818-143008.png',
    description: '执行完成时的页面状态快照'
  },
  {
    evidenceId: 'ev-003',
    type: 'api_result',
    title: '闸门调度风险评估报告',
    time: '2026-08-18 15:21:00',
    description: '风险评分: 0.87 (高风险)，原因: 闸门开度调整涉及下游水位安全'
  },
  {
    evidenceId: 'ev-004',
    type: 'operator_confirm',
    title: '等待操作员确认',
    time: '2026-08-18 15:22:30',
    description: '高风险操作已暂停，等待操作员人工确认后继续执行'
  },
  {
    evidenceId: 'ev-005',
    type: 'log',
    title: '任务修订历史',
    time: '2026-08-18 15:22:30',
    description: 'revision 1 → revision 2: 调整目标开度从 1.5m 修正为 1.2m'
  }
];

/**
 * 人机协同可控操作能力列表
 */
export const CONTROL_ACTIONS = [
  {
    key: 'confirmation',
    label: '人工确认',
    icon: '🛡️',
    description: '高风险操作需人工确认',
    highlight: true
  },
  {
    key: 'cancel',
    label: '取消任务',
    icon: '⛔',
    description: '执行中任务可中止',
    highlight: false
  },
  {
    key: 'correction',
    label: '参数纠正',
    icon: '🔄',
    description: '可对参数或对象重新修正',
    highlight: false
  },
  {
    key: 'undo',
    label: '撤销操作',
    icon: '↩️',
    description: '支持可逆动作撤销',
    highlight: false
  },
  {
    key: 'evidence',
    label: '证据记录',
    icon: '📋',
    description: '全流程保留证据引用',
    highlight: false
  }
];

