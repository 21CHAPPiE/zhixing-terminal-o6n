"""Fallback for speech recognition typos in object names (e.g. 古贤 heard as 古县).

The page reports the objects it can select (``selectableTargets``).  When the LLM
returns ``cesium.selectObject`` without one of those objectIds, the spoken text is
matched against the names/aliases by pinyin (homophones and near-homophones) and
by character edit distance.  Only a unique best candidate is accepted; several
equally good candidates are reported back so the user can choose.

Pinyin comes from the local Melo TTS lexicon (``<char> <initial> <final> <tone>``),
so no extra dependency is needed; without it only character distance is used.
"""

from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[2]
LEXICON = Path(os.environ.get(
    "TARGET_PINYIN_LEXICON", ROOT / ".tools/speech/models/vits-melo-tts-zh_en/lexicon.txt"))
# Generic suffixes that ASR / users drop or swap freely; matching uses the core name.
SUFFIXES = ("水利枢纽", "枢纽工程", "水库", "枢纽", "工程", "水电站", "电站", "大坝", "调蓄池", "片区", "区域")
# Near-homophone pairs that zipformer frequently confuses (finals / initials).
_FUZZY = (("ing", "in"), ("eng", "en"), ("ang", "an"), ("zh", "z"), ("ch", "c"), ("sh", "s"), ("l", "n"), ("f", "h"))


@lru_cache(maxsize=1)
def _char_pinyin() -> Dict[str, str]:
    table: Dict[str, str] = {}
    try:
        with open(LEXICON, encoding="utf-8") as handle:
            for line in handle:
                parts = line.split()
                if len(parts) >= 3 and len(parts[0]) == 1 and "一" <= parts[0] <= "鿿":
                    # "<char> <initial> <final> <tone...>" or "<char> <final> <tone>"
                    syllable = "".join(p for p in parts[1:] if not p.isdigit())
                    table.setdefault(parts[0], syllable.lower())
    except OSError:
        pass
    return table


def _loose(syllable: str) -> str:
    for strict, loose in _FUZZY:
        syllable = syllable.replace(strict, loose)
    return syllable


def _pinyin(text: str, loose: bool = False) -> List[str]:
    table = _char_pinyin()
    out = []
    for char in text:
        syllable = table.get(char, char)
        out.append(_loose(syllable) if loose else syllable)
    return out


def _distance(a: Sequence, b: Sequence) -> int:
    previous = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        current = [i]
        for j, y in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (x != y)))
        previous = current
    return previous[-1]


def core_name(name: str) -> str:
    name = re.sub(r"\s+", "", str(name or ""))
    for suffix in SUFFIXES:
        if len(name) > len(suffix) + 1 and name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def _names(target: dict) -> List[str]:
    names = [target.get("displayName", "")] + list(target.get("aliases") or [])
    cores = {core_name(n) for n in names if isinstance(n, str) and n.strip()}
    return [c for c in cores if len(c) >= 2]


def _window_score(text: str, name: str) -> float:
    """Best similarity (1.0 = exact) of ``name`` against any same-length window of ``text``."""
    if name in text:
        return 1.0
    n = len(name)
    if len(text) < n:
        return 0.0
    exact_py, loose_py = _pinyin(name), _pinyin(name, loose=True)
    best = 0.0
    for start in range(len(text) - n + 1):
        window = text[start:start + n]
        if _pinyin(window) == exact_py:
            score = 0.97                      # homophone typo: 古县 / 古贤
        elif _pinyin(window, loose=True) == loose_py:
            score = 0.93                      # near-homophone: 薛峰 / 雪分
        else:
            chars = 1 - _distance(window, name) / n
            sounds = 1 - _distance(_pinyin(window, True), loose_py) / n
            score = max(chars, sounds) * 0.9  # one wrong syllable in a 3+ char name
        best = max(best, score)
    return best


def match_targets(text: str, targets: Iterable[dict], threshold: float = 0.6) -> Tuple[Optional[dict], List[dict]]:
    """Return (unique_match, ambiguous_candidates)."""
    compact = re.sub(r"[\s，。,.！!？?、]", "", str(text or ""))
    scored = []
    for target in targets or []:
        if not isinstance(target, dict) or not target.get("objectId"):
            continue
        names = _names(target)
        if not names:
            continue
        score = max(_window_score(compact, name) for name in names)
        # A 2-char name with one wrong, non-homophone character is too weak to act on.
        if score < 0.9 and min(len(n) for n in names) <= 2:
            continue
        if score >= threshold:
            scored.append((score, target))
    if not scored:
        return None, []
    scored.sort(key=lambda item: item[0], reverse=True)
    top = scored[0][0]
    best = [target for score, target in scored if top - score < 0.02]
    if len(best) == 1:
        return best[0], []
    return None, best


def object_reference(target: dict) -> dict:
    return {"objectId": str(target["objectId"]), "objectType": str(target.get("objectType") or "reservoir"),
            "displayName": str(target.get("displayName") or target["objectId"])}
