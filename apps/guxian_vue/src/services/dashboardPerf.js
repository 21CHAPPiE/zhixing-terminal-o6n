// 大屏性能计数：Cesium 拾取的最近一次耗时与累计次数，供 ?debug=1 的角落小窗显示。
// 只做计数，开销是每次拾取两次 performance.now()。
const stats = { lastPickMs: null, lastPickKind: '', pickCount: 0 }

export function recordPick(ms, kind) {
  stats.lastPickMs = ms
  stats.lastPickKind = kind
  stats.pickCount += 1
}

export function pickStats() {
  return { ...stats }
}
