from __future__ import annotations

from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = APP_DIR / "data"
LOG_DIR = APP_DIR / "logs"

DATA_DIR.mkdir(parents=True, exist_ok=True)
LOG_DIR.mkdir(parents=True, exist_ok=True)

LLM_LOG_FILE = LOG_DIR / "llm_diagnostics.log"
PREPROCESS_LOG_FILE = LOG_DIR / "preprocess_diagnostics.log"
RUNTIME_FLOW_LOG_FILE = LOG_DIR / "runtime_flow.log"
