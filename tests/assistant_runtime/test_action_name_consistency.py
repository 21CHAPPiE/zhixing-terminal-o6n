"""Python、TypeScript 与 JSON 的冻结动作名称一致性测试。"""

from __future__ import annotations

import json
import re
from pathlib import Path

from src.assistant_runtime.action_contracts import ACTION_NAMES


ROOT = Path(__file__).resolve().parents[2]
TS_ACTIONS = ROOT / "packages" / "protocol" / "src" / "actions.ts"
JSON_CATALOG = ROOT / "schemas" / "actions" / "catalog.json"


def _typescript_action_names(source: str) -> tuple[str, ...]:
    block = source.split("export const ACTION_NAMES = [", 1)[1].split("] as const", 1)[0]
    return tuple(re.findall(r"'([a-z][A-Za-z0-9_]*\.[a-zA-Z][A-Za-z0-9_]*)'", block))


def _typescript_map_names(source: str, interface_name: str) -> set[str]:
    block = source.split(f"export interface {interface_name} {{", 1)[1].split("}\n", 1)[0]
    return set(re.findall(r"'([a-z][A-Za-z0-9_]*\.[a-zA-Z][A-Za-z0-9_]*)'\s*:", block))


def test_python_typescript_and_json_action_names_are_identical() -> None:
    ts_source = TS_ACTIONS.read_text(encoding="utf-8")
    catalog = json.loads(JSON_CATALOG.read_text(encoding="utf-8"))

    typescript_names = _typescript_action_names(ts_source)
    json_names = tuple(action["name"] for action in catalog["actions"])

    assert ACTION_NAMES == typescript_names == json_names


def test_typescript_input_and_output_maps_cover_all_frozen_actions() -> None:
    ts_source = TS_ACTIONS.read_text(encoding="utf-8")
    frozen = set(ACTION_NAMES)

    assert _typescript_map_names(ts_source, "ActionInputByName") == frozen
    assert _typescript_map_names(ts_source, "ActionOutputByName") == frozen

