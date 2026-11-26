"""比赛 MVP 五动作契约、Pydantic 模型和 JSON Schema 测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from src.assistant_runtime.action_contracts import (
    ACTION_INPUT_MODELS,
    ACTION_NAMES,
    ACTION_OUTPUT_MODELS,
    ActionName,
    FloodRunAnalysisInput,
    load_action_contract_catalog,
)


ROOT = Path(__file__).resolve().parents[2]
SCHEMA_DIR = ROOT / "schemas" / "actions"


def _load_json(name: str) -> dict:
    with (SCHEMA_DIR / name).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _validator(common_schema: dict, definition: str) -> Draft202012Validator:
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$ref": f"#/$defs/{definition}",
        "$defs": common_schema["$defs"],
    }
    return Draft202012Validator(schema)


@pytest.fixture()
def dynamic_target() -> dict:
    return {
        "objectId": "scene-object-from-pointer-42",
        "objectType": "reservoir",
        "displayName": "当前指向对象",
    }


@pytest.fixture()
def analysis_artifact(dynamic_target: dict) -> dict:
    return {
        "analysisId": "analysis-request-42",
        "target": dynamic_target,
        "horizonHours": 6,
        "source": {
            "kind": "fastapi",
            "service": "configured-hydro-service",
            "endpoint": "/configured/risk-operation",
            "requestId": "upstream-request-42",
        },
        "range": {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "id": "range-feature-42",
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[[110.0, 35.0], [110.1, 35.0], [110.0, 35.1], [110.0, 35.0]]],
                    },
                    "properties": {
                        "timestepHours": 6,
                        "riskLevel": "high",
                        "waterDepthMeters": 1.25,
                    },
                }
            ],
        },
        "metrics": {
            "riskLevel": "high",
            "maxInundationAreaKm2": 2.4,
            "generatedAt": "2026-07-27T08:00:00Z",
        },
    }


def test_catalog_has_exact_five_actions() -> None:
    catalog = load_action_contract_catalog()
    names = tuple(action.name.value for action in catalog.actions)

    assert names == ACTION_NAMES
    assert len(names) == len(set(names)) == 5


def test_catalog_and_common_are_valid_draft_2020_12_schemas() -> None:
    contract_schema = _load_json("contract.schema.json")
    common_schema = _load_json("common.schema.json")
    catalog = _load_json("catalog.json")

    Draft202012Validator.check_schema(contract_schema)
    Draft202012Validator.check_schema(common_schema)
    Draft202012Validator(contract_schema).validate(catalog)

    for definition in common_schema["$defs"].values():
        Draft202012Validator.check_schema(definition)

    for action in catalog["actions"]:
        for schema_field in ("inputSchema", "outputSchema"):
            reference = action[schema_field]["$ref"]
            prefix = "./common.schema.json#/$defs/"
            assert reference.startswith(prefix)
            assert reference.removeprefix(prefix) in common_schema["$defs"]


def test_python_model_maps_cover_only_frozen_actions() -> None:
    expected = set(ActionName)
    assert set(ACTION_INPUT_MODELS) == expected
    assert set(ACTION_OUTPUT_MODELS) == expected


def test_json_schemas_accept_dynamic_pydantic_contract_values(
    dynamic_target: dict,
    analysis_artifact: dict,
) -> None:
    common = _load_json("common.schema.json")
    cases = {
        "CesiumSelectObjectInput": {"target": dynamic_target, "locate": True},
        "CesiumSelectObjectOutput": {
            "success": True,
            "selectedTarget": dynamic_target,
            "located": True,
            "previousTarget": None,
            "undoToken": "undo-select-42",
        },
        "UiOpenPanelInput": {"panelId": "flood-analysis", "focus": True},
        "UiOpenPanelOutput": {
            "success": True,
            "panelId": "flood-analysis",
            "opened": True,
            "wasAlreadyOpen": False,
            "undoToken": "undo-panel-42",
        },
        "FloodRunAnalysisInput": {
            "target": dynamic_target,
            "horizonHours": 6,
            "confirmationId": "confirmation-42",
            "analysisRequestId": "analysis-request-42",
        },
        "FloodRunAnalysisOutput": {"success": True, "analysis": analysis_artifact},
        "FloodShowRangeInput": {"analysis": analysis_artifact},
        "FloodShowRangeOutput": {
            "success": True,
            "analysisId": "analysis-request-42",
            "layerIds": ["analysis-layer-42"],
            "renderedFeatureCount": 1,
            "undoToken": "undo-render-42",
        },
        "UiClearAnalysisInput": {"analysisId": "analysis-request-42"},
        "UiClearAnalysisOutput": {
            "success": True,
            "analysisId": "analysis-request-42",
            "clearedLayerIds": ["analysis-layer-42"],
            "undoToken": "undo-clear-42",
        },
    }

    for definition, value in cases.items():
        _validator(common, definition).validate(value)

    python_cases = {
        ActionName.CESIUM_SELECT_OBJECT: (cases["CesiumSelectObjectInput"], cases["CesiumSelectObjectOutput"]),
        ActionName.UI_OPEN_PANEL: (cases["UiOpenPanelInput"], cases["UiOpenPanelOutput"]),
        ActionName.FLOOD_RUN_ANALYSIS: (cases["FloodRunAnalysisInput"], cases["FloodRunAnalysisOutput"]),
        ActionName.FLOOD_SHOW_RANGE: (cases["FloodShowRangeInput"], cases["FloodShowRangeOutput"]),
        ActionName.UI_CLEAR_ANALYSIS: (cases["UiClearAnalysisInput"], cases["UiClearAnalysisOutput"]),
    }
    for name, (input_value, output_value) in python_cases.items():
        ACTION_INPUT_MODELS[name].model_validate(input_value)
        ACTION_OUTPUT_MODELS[name].model_validate(output_value)


def test_run_analysis_requires_dynamic_target_six_hours_confirmation_and_idempotency(
    dynamic_target: dict,
) -> None:
    valid = {
        "target": dynamic_target,
        "horizonHours": 6,
        "confirmationId": "confirmation-42",
        "analysisRequestId": "analysis-request-42",
    }
    FloodRunAnalysisInput.model_validate(valid)

    for invalid in (
        {**valid, "horizonHours": 5},
        {**valid, "confirmationId": ""},
        {**valid, "analysisRequestId": ""},
        {**valid, "target": {**dynamic_target, "objectId": ""}},
    ):
        with pytest.raises(ValidationError):
            FloodRunAnalysisInput.model_validate(invalid)


def test_run_analysis_contract_is_fail_closed_and_render_free() -> None:
    catalog = load_action_contract_catalog()
    contract = next(action for action in catalog.actions if action.name == ActionName.FLOOD_RUN_ANALYSIS)
    forbidden = " ".join(contract.execute.mustNot)
    steps = " ".join(contract.execute.steps)

    assert contract.riskLevel.value == "write"
    assert contract.undo.supported is False
    assert "禁止本地 fallback" in steps
    assert "固定水库 ID" in forbidden
    assert "模拟结果生成器" in forbidden
    assert "渲染 Cesium 图层" in forbidden


def test_clear_analysis_is_scoped_and_undoable() -> None:
    catalog = load_action_contract_catalog()
    contract = next(action for action in catalog.actions if action.name == ActionName.UI_CLEAR_ANALYSIS)
    forbidden = " ".join(contract.execute.mustNot)

    assert contract.undo.supported is True
    assert contract.undo.stateTokenRequired is True
    assert "影响其他 analysisId" in forbidden
    assert "删除后端分析产物" in forbidden
