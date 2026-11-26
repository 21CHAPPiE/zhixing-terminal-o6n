/** 比赛 MVP 的五动作共享 TypeScript 契约。 */

export const ACTION_NAMES = [
  'cesium.selectObject',
  'ui.openPanel',
  'flood.runAnalysis',
  'flood.showRange',
  'ui.clearAnalysis',
] as const

export type ActionName = (typeof ACTION_NAMES)[number]
export type ActionRiskLevel = 'read' | 'write' | 'critical'
export type TargetType = 'reservoir' | 'region'
export type AnalysisSourceKind = 'fastapi' | 'business-api'

export type ActionErrorCode =
  | 'PARAM_INVALID'
  | 'ACTION_TIMEOUT'
  | 'ACTION_FAILED'
  | 'SCENE_NOT_READY'
  | 'TARGET_NOT_FOUND'
  | 'TARGET_TYPE_UNSUPPORTED'
  | 'CAMERA_LOCATE_FAILED'
  | 'PANEL_NOT_FOUND'
  | 'PANEL_OPEN_FAILED'
  | 'CONFIRMATION_REQUIRED'
  | 'CONFIRMATION_EXPIRED'
  | 'TARGET_MAPPING_NOT_FOUND'
  | 'ANALYSIS_SERVICE_UNAVAILABLE'
  | 'ANALYSIS_SERVICE_FAILED'
  | 'ANALYSIS_RESULT_INVALID'
  | 'ANALYSIS_NOT_FOUND'
  | 'RANGE_DATA_INVALID'
  | 'LAYER_RENDER_FAILED'
  | 'CLEAR_FAILED'
  | 'UNDO_UNAVAILABLE'
  | 'RESTORE_FAILED'

export interface ObjectReference {
  objectId: string
  objectType: TargetType
  displayName: string
}

export interface GeoJsonGeometry {
  type: 'Polygon' | 'MultiPolygon'
  coordinates: unknown[]
}

export interface FloodRangeProperties {
  timestepHours: number
  riskLevel: string
  waterDepthMeters?: number | null
}

export interface FloodRangeFeature {
  type: 'Feature'
  id: string
  geometry: GeoJsonGeometry
  properties: FloodRangeProperties
}

export interface FloodRangeFeatureCollection {
  type: 'FeatureCollection'
  features: FloodRangeFeature[]
}

export interface AnalysisSource {
  kind: AnalysisSourceKind
  service: string
  endpoint: string
  requestId: string
}

export interface FloodRiskMetrics {
  riskLevel: string
  maxInundationAreaKm2: number
  generatedAt: string
}

export interface FloodAnalysisArtifact {
  analysisId: string
  target: ObjectReference
  horizonHours: 6
  source: AnalysisSource
  range: FloodRangeFeatureCollection
  metrics: FloodRiskMetrics
}

export interface ActionFailure {
  success: false
  error: {
    code: ActionErrorCode
    message: string
    retryable: boolean
    details: Record<string, unknown>
  }
}

export interface CesiumSelectObjectInput {
  target: ObjectReference
  locate?: boolean
}

export interface CesiumSelectObjectOutput {
  success: true
  selectedTarget: ObjectReference
  located: boolean
  previousTarget: ObjectReference | null
  undoToken: string
}

export interface UiOpenPanelInput {
  panelId: 'flood-analysis'
  focus?: boolean
}

export interface UiOpenPanelOutput {
  success: true
  panelId: 'flood-analysis'
  opened: boolean
  wasAlreadyOpen: boolean
  undoToken: string
}

export interface FloodRunAnalysisInput {
  target: ObjectReference
  horizonHours: 6
  confirmationId: string
  analysisRequestId: string
}

export interface FloodRunAnalysisOutput {
  success: true
  analysis: FloodAnalysisArtifact
}

export interface FloodShowRangeInput {
  analysis: FloodAnalysisArtifact
}

export interface FloodShowRangeOutput {
  success: true
  analysisId: string
  layerIds: string[]
  renderedFeatureCount: number
  undoToken: string
}

export interface UiClearAnalysisInput {
  analysisId: string
}

export interface UiClearAnalysisOutput {
  success: true
  analysisId: string
  clearedLayerIds: string[]
  undoToken: string
}

export interface ActionInputByName {
  'cesium.selectObject': CesiumSelectObjectInput
  'ui.openPanel': UiOpenPanelInput
  'flood.runAnalysis': FloodRunAnalysisInput
  'flood.showRange': FloodShowRangeInput
  'ui.clearAnalysis': UiClearAnalysisInput
}

export interface ActionOutputByName {
  'cesium.selectObject': CesiumSelectObjectOutput
  'ui.openPanel': UiOpenPanelOutput
  'flood.runAnalysis': FloodRunAnalysisOutput
  'flood.showRange': FloodShowRangeOutput
  'ui.clearAnalysis': UiClearAnalysisOutput
}

export type ActionInput<TName extends ActionName> = ActionInputByName[TName]
export type ActionOutput<TName extends ActionName> = ActionOutputByName[TName]

export interface ExecuteSemantics {
  owner: 'frontend' | 'backend-adapter'
  steps: string[]
  mustNot: string[]
}

export interface UndoSemantics {
  supported: boolean
  stateTokenRequired: boolean
  semantics: string
}

export interface ActionErrorDefinition {
  code: ActionErrorCode
  when: string
  retryable: boolean
}

export interface CompetitionActionContract<TName extends ActionName = ActionName> {
  name: TName
  description: string
  inputSchema: Record<string, unknown>
  outputSchema: Record<string, unknown>
  riskLevel: ActionRiskLevel
  timeout: number
  execute: ExecuteSemantics
  undo: UndoSemantics
  errorCodes: ActionErrorDefinition[]
}

