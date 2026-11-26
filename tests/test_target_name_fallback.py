"""Speech-typo tolerant object names: pinyin / edit-distance fallback for cesium.selectObject."""

import pytest

from src.assistant_runtime import target_names
from src.assistant_runtime.intent_resolver_adapter import IntentResolution
from src.assistant_runtime.runtime_container import RuntimeContainer

TARGETS = [
    {"objectId": "gx", "objectType": "reservoir", "displayName": "古贤水利枢纽", "aliases": ["古贤水库", "黄河古贤"]},
    {"objectId": "xf", "objectType": "reservoir", "displayName": "薛峰水库", "aliases": ["薛峰"]},
    {"objectId": "lt", "objectType": "reservoir", "displayName": "龙潭水库", "aliases": ["龙潭"]},
    {"objectId": "dz", "objectType": "reservoir", "displayName": "东庄水库", "aliases": ["东庄"]},
    {"objectId": "xdk", "objectType": "reservoir", "displayName": "小道口水库", "aliases": ["小道口"]},
    {"objectId": "xjl", "objectType": "reservoir", "displayName": "喜家岭调蓄水库", "aliases": ["喜家岭"]},
]

needs_lexicon = pytest.mark.skipif(not target_names._char_pinyin(), reason="Melo lexicon not installed")


@needs_lexicon
@pytest.mark.parametrize("text,expected", [
    ("定位到古县水库", "gx"), ("跳转到谷贤水利枢纽", "gx"), ("看看雪峰水库", "xf"), ("选中学峰水库", "xf"),
    ("打开龙谈水库", "lt"), ("去东装水库", "dz"), ("定位小道沟水库", "xdk"), ("跳到西家林水库", "xjl"),
])
def test_homophone_typos_match_unique_target(text, expected):
    match, ambiguous = target_names.match_targets(text, TARGETS)
    assert match and match["objectId"] == expected and not ambiguous


@pytest.mark.parametrize("text", ["今天天气怎么样", "打开一个水库", ""])
def test_unrelated_text_matches_nothing(text):
    assert target_names.match_targets(text, TARGETS) == (None, [])


@needs_lexicon
def test_equally_close_candidates_are_reported_not_guessed():
    twins = [{"objectId": "a", "objectType": "reservoir", "displayName": "古贤水库"},
             {"objectId": "b", "objectType": "reservoir", "displayName": "谷贤水库"}]
    match, ambiguous = target_names.match_targets("定位古县水库", twins)
    assert match is None and {t["objectId"] for t in ambiguous} == {"a", "b"}


def _fallback(text, resolution, resolved_target=None):
    return RuntimeContainer._apply_target_name_fallback(
        RuntimeContainer, text, resolution, resolved_target, {"selectableTargets": TARGETS})


@needs_lexicon
def test_runtime_fixes_llm_target_that_is_not_in_the_list():
    llm = IntentResolution(success=True, action_name="cesium.selectObject",
                           arguments={"target": {"objectId": "古县水库", "objectType": "reservoir",
                                                 "displayName": "古县水库"}}, confidence=0.7)
    fixed, error = _fallback("定位古县水库", llm)
    assert error is None and fixed.arguments["target"] == {
        "objectId": "gx", "objectType": "reservoir", "displayName": "古贤水利枢纽"}


@needs_lexicon
def test_runtime_turns_unactionable_locate_request_into_select():
    llm = IntentResolution(success=False, error_code="INTENT_NOT_ACTIONABLE", chat_reply="没有找到古县水库")
    fixed, error = _fallback("跳转到古县水库", llm)
    assert error is None and fixed.success and fixed.action_name == "cesium.selectObject"
    assert fixed.arguments["target"]["objectId"] == "gx" and fixed.chat_reply == ""


def test_runtime_keeps_valid_llm_target_pointing_target_and_chat():
    ok = IntentResolution(success=True, action_name="cesium.selectObject",
                          arguments={"target": {"objectId": "xf", "objectType": "reservoir", "displayName": "薛峰水库"}})
    assert _fallback("定位雪峰水库", ok) == (ok, None)
    assert _fallback("定位古县水库", ok, resolved_target={"objectId": "lt"}) == (ok, None)
    chat = IntentResolution(success=False, chat_reply="你好")
    assert _fallback("今天天气怎么样", chat) == (chat, None)
