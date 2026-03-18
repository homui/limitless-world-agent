from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from typing import Any

from app.log_paths import RUNTIME_FLOW_LOG_FILE

_LOCK = threading.Lock()


def _safe(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        return {str(key): _safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_safe(item) for item in value]
    try:
        return str(value)
    except Exception:
        return repr(value)


def log_runtime(stage: str, **payload: Any) -> None:
    record = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "stage": stage,
        **{key: _safe(value) for key, value in payload.items()},
    }
    line = json.dumps(record, ensure_ascii=False)
    if os.getenv("LIMITLESS_RUNTIME_STDOUT", "1") not in {"0", "false", "False"}:
        print(f"[runtime] {line}", flush=True)
    with _LOCK:
        with RUNTIME_FLOW_LOG_FILE.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
