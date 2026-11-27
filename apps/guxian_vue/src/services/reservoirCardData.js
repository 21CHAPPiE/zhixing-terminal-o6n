// 水库悬停卡片的数据：卡片显示和上报给 Runtime 的语音上下文都用这一个函数，
// 保证大模型回答“这个水库现在什么状态”时用的就是卡片上看到的那份数据。

const NO_DATA = '暂无实时数据'

function present(value) {
  return value !== null && value !== undefined && value !== ''
}

function valueText(value, unit) {
  return present(value) ? `${value} ${unit}` : NO_DATA
}

export function reservoirCardData(target) {
  if (!target) return null
  const data = target.data || target.businessData || {}
  const snapshot = data.snapshot || {}
  const isDemo = String(data.sourceLevel || '').includes('demo')
  const level = present(snapshot.level) ? snapshot.level : null
  const inflow = present(snapshot.inflow) ? snapshot.inflow : null
  return {
    name: target.displayName || target.name || '',
    status: data.status || data.warning || data.alarm || snapshot.status || '暂无结构化预警',
    level,
    levelUnit: 'm',
    inflow,
    inflowUnit: 'm³/s',
    levelText: valueText(level, 'm'),
    inflowText: valueText(inflow, 'm³/s'),
    dataSource: isDemo ? '演示数据' : '现有目录',
    isDemo,
  }
}
