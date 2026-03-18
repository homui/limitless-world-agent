from __future__ import annotations

import json
import re
from typing import Any


JSON_BLOCK = re.compile(r"\{[\s\S]*\}|\[[\s\S]*\]")


def extract_json(text: str) -> Any | None:
    text = (text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except Exception:
        pass
    match = JSON_BLOCK.search(text)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except Exception:
        return None


def clamp(value: int, lower: int, upper: int) -> int:
    return max(lower, min(upper, value))


def dedupe_keep_order(items: list[str], limit: int | None = None) -> list[str]:
    result: list[str] = []
    for item in items:
        text = str(item).strip()
        if not text or text in result:
            continue
        result.append(text)
        if limit is not None and len(result) >= limit:
            break
    return result
