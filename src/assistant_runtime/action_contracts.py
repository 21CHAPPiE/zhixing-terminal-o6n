"""比赛 MVP 的五动作共享契约模型。

本模块只定义跨运行时数据边界，不注册动作、不执行分析，也不接入生产入口。
JSON 字段保持 camelCase，以便与 TypeScript 和动作目录直接交换。
"""

from __future__ import annotations

import json
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Literal, Mapping, Optional, Tuple, Type

from pydantic import BaseModel, ConfigDict, Field

from .protocol import RiskLevel


class ActionName(str, Enum):
    CESIUM_SELECT_OBJECT = "cesium.selectObject"
    UI_OPEN_PANEL = "ui.openPanel"
    FLOOD_RUN_ANALYSIS = "flood.runAnalysis"
    FLOOD_SHOW_RANGE = "flood.showRange"
    UI_CLEAR_ANALYSIS = "ui.clearAnalysis"


ACTION_NAMES: Tuple[str, ...] = tuple(action.value for action in ActionName)


class TargetType(str, Enum):
    RESERVOIR = "reservoir"
    REGION = "region"


class AnalysisSourceKind(str, Enum):
    FASTAPI = "fastapi"
    BUSINESS_API = "business-api"


class ActionErrorCode(str, Enum):
    PARAM_INVALID = "PARAM_INVALID"
    ACTION_TIMEOUT = "ACTION_TIMEOUT"
    ACTION_FAILED = "ACTION_FAILED"
    SCENE_NOT_READY = "SCENE_NOT_READY"
    TARGET_NOT_FOUND = "TARGET_NOT_FOUND"
    TARGET_TYPE_UNSUPPORTED = "TARGET_TYPE_UNSUPPORTED"
    CAMERA_LOCATE_FAILED = "CAMERA_LOCATE_FAILED"
    PANEL_NOT_FOUND = "PANEL_NOT_FOUND"
    PANEL_OPEN_FAILED = "PANEL_OPEN_FAILED"
    CONFIRMATION_REQUIRED = "CONFIRMATION_REQUIRED"
    CONFIRMATION_EXPIRED = "CONFIRMATION_EXPIRED"
    TARGET_MAPPING_NOT_FOUND = "TARGET_MAPPING_NOT_FOUND"
    ANALYSIS_SERVICE_UNAVAILABLE = "ANALYSIS_SERVICE_UNAVAILABLE"
    ANALYSIS_SERVICE_FAILED = "ANALYSIS_SERVICE_FAILED"
    ANALYSIS_RESULT_INVALID = "ANALYSIS_RESULT_INVALID"
    ANALYSIS_NOT_FOUND = "ANALYSIS_NOT_FOUND"
    RANGE_DATA_INVALID = "RANGE_DATA_INVALID"
    LAYER_RENDER_FAILED = "LAYER_RENDER_FAILED"
    CLEAR_FAILED = "CLEAR_FAILED"
    UNDO_UNAVAILABLE = "UNDO_UNAVAILABLE"
    RESTORE_FAILED = "RESTORE_FAILED"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ObjectReference(StrictModel):
    objectId: str = Field(min_length=1)
    objectType: TargetType
    displayName: str = Field(min_length=1)


class GeoJsonGeometry(StrictModel):
    type: Literal["Polygon", "MultiPolygon"]
    coordinates: List[Any] = Field(min_length=1)


class FloodRangeProperties(StrictModel):
    timestepHours: int = Field(ge=0, le=6)
    riskLevel: str = Field(min_length=1)
    waterDepthMeters: Optional[float] = Field(default=None, ge=0)


class FloodRangeFeature(StrictModel):
    type: Literal["Feature"] = "Feature"
    id: str = Field(min_length=1)
    geometry: GeoJsonGeometry
    properties: FloodRangeProperties


class FloodRangeFeatureCollection(StrictModel):
    type: Literal["FeatureCollection"] = "FeatureCollection"
    features: List[FloodRangeFeature] = Field(min_length=1)


class AnalysisSource(StrictModel):
    kind: AnalysisSourceKind
    service: str = Field(min_length=1)
    endpoint: str = Field(min_length=1)
    requestId: str = Field(min_length=1)


class FloodRiskMetrics(StrictModel):
    riskLevel: str = Field(min_length=1)
    maxInundationAreaKm2: float = Field(ge=0)
    generatedAt: str = Field(min_length=1)


class FloodAnalysisArtifact(StrictModel):
    analysisId: str = Field(min_length=1)
    target: ObjectReference
    horizonHours: Literal[6]
    source: AnalysisSource
    range: FloodRangeFeatureCollection
    metrics: FloodRiskMetrics


class ActionFailureDetail(StrictModel):
    code: ActionErrorCode
    message: str = Field(min_length=1)
    retryable: bool
    details: Dict[str, Any] = Field(default_factory=dict)


class ActionFailure(StrictModel):
    success: Literal[False]
    error: ActionFailureDetail


class CesiumSelectObjectInput(StrictModel):
    target: ObjectReference
    locate: bool = True


class CesiumSelectObjectOutput(StrictModel):
    success: Literal[True]
    selectedTarget: ObjectReference
    located: bool
    previousTarget: Optional[ObjectReference] = None
    undoToken: str = Field(min_length=1)


class UiOpenPanelInput(StrictModel):
    panelId: Literal["flood-analysis"]
    focus: bool = True


class UiOpenPanelOutput(StrictModel):
    success: Literal[True]
    panelId: Literal["flood-analysis"]
    opened: bool
    wasAlreadyOpen: bool
    undoToken: str = Field(min_length=1)


class FloodRunAnalysisInput(StrictModel):
    target: ObjectReference
    horizonHours: Literal[6]
    confirmationId: str = Field(min_length=1)
    analysisRequestId: str = Field(min_length=1)


class FloodRunAnalysisOutput(StrictModel):
    success: Literal[True]
    analysis: FloodAnalysisArtifact


class FloodShowRangeInput(StrictModel):
    analysis: FloodAnalysisArtifact


class FloodShowRangeOutput(StrictModel):
    success: Literal[True]
    analysisId: str = Field(min_length=1)
    layerIds: List[str] = Field(min_length=1)
    renderedFeatureCount: int = Field(ge=1)
    undoToken: str = Field(min_length=1)


class UiClearAnalysisInput(StrictModel):
    analysisId: str = Field(min_length=1)


class UiClearAnalysisOutput(StrictModel):
    success: Literal[True]
    analysisId: str = Field(min_length=1)
    clearedLayerIds: List[str] = Field(min_length=1)
    undoToken: str = Field(min_length=1)


class ExecuteSemantics(StrictModel):
    owner: Literal["frontend", "backend-adapter"]
    steps: List[str] = Field(min_length=1)
    mustNot: List[str] = Field(default_factory=list)


class UndoSemantics(StrictModel):
    supported: bool
    stateTokenRequired: bool
    semantics: str = Field(min_length=1)


class ErrorCodeDefinition(StrictModel):
    code: ActionErrorCode
    when: str = Field(min_length=1)
    retryable: bool


class ActionContract(StrictModel):
    name: ActionName
    description: str = Field(min_length=1)
    inputSchema: Dict[str, Any]
    outputSchema: Dict[str, Any]
    riskLevel: RiskLevel
    timeout: int = Field(gt=0, description="毫秒")
    execute: ExecuteSemantics
    undo: UndoSemantics
    errorCodes: List[ErrorCodeDefinition] = Field(min_length=1)


class ActionContractCatalog(StrictModel):
    schemaVersion: Literal["1.0.0"]
    actions: List[ActionContract] = Field(min_length=5, max_length=5)


ACTION_INPUT_MODELS: Mapping[ActionName, Type[BaseModel]] = {
    ActionName.CESIUM_SELECT_OBJECT: CesiumSelectObjectInput,
    ActionName.UI_OPEN_PANEL: UiOpenPanelInput,
    ActionName.FLOOD_RUN_ANALYSIS: FloodRunAnalysisInput,
    ActionName.FLOOD_SHOW_RANGE: FloodShowRangeInput,
    ActionName.UI_CLEAR_ANALYSIS: UiClearAnalysisInput,
}

ACTION_OUTPUT_MODELS: Mapping[ActionName, Type[BaseModel]] = {
    ActionName.CESIUM_SELECT_OBJECT: CesiumSelectObjectOutput,
    ActionName.UI_OPEN_PANEL: UiOpenPanelOutput,
    ActionName.FLOOD_RUN_ANALYSIS: FloodRunAnalysisOutput,
    ActionName.FLOOD_SHOW_RANGE: FloodShowRangeOutput,
    ActionName.UI_CLEAR_ANALYSIS: UiClearAnalysisOutput,
}


def default_catalog_path() -> Path:
    return Path(__file__).resolve().parents[2] / "schemas" / "actions" / "catalog.json"


def load_action_contract_catalog(path: Optional[Path] = None) -> ActionContractCatalog:
    """读取并用 Pydantic 校验冻结的动作目录。"""
    catalog_path = path or default_catalog_path()
    with catalog_path.open("r", encoding="utf-8") as handle:
        return ActionContractCatalog.model_validate(json.load(handle))

