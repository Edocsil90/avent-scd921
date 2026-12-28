"""The translations stay complete."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

FOLDER = Path(__file__).parent.parent / "custom_components/avent_scd921/translations"


def flatten(node: Any, path: str = "") -> dict[str, str]:
    if isinstance(node, str):
        return {path: node}
    return {
        k: v
        for key, sub in node.items()
        for k, v in flatten(sub, f"{path}.{key}").items()
    }


def test_portuguese_matches_english() -> None:
    english, portuguese = (
        flatten(json.loads((FOLDER / f"{language}.json").read_text(encoding="utf-8")))
        for language in ("en", "pt")
    )
    assert english.keys() == portuguese.keys()
    for key, text in english.items():
        assert re.findall(r"{\w+}", text) == re.findall(r"{\w+}", portuguese[key]), key
