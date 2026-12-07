"""Configuration for refactored dailySum & wordcloud plugin (no hardcoded secrets)."""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger("dailySum.config")

MODULE_DIR = Path(__file__).resolve().parent
DATA_DIR = MODULE_DIR / "data"
DB_PATH = DATA_DIR / "chat_history.db"
TEMPLATE_DIR = MODULE_DIR / "templates"
TEMP_DIR = MODULE_DIR / "temp"
SECRETS_PATH = MODULE_DIR / "secrets.json"

# Default LLM settings (DeepSeek OpenAI-compatible API)
DEFAULT_LLM_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_LLM_MODEL = "deepseek-chat"
LLM_TIMEOUT_SECONDS = 90.0
LLM_MAX_INPUT_MESSAGES = 450      # Cap messages sent to LLM to control token cost & speed
LLM_MAX_INPUT_CHARS = 18000

# Retention & scheduling
RETENTION_DAYS = 30               # Keep 30 days of chat history in SQLite
DAILY_REPORT_HOUR = 8
DAILY_REPORT_MINUTE = 30
AUTO_REPORT_MIN_MESSAGES = 20     # Skip quiet groups during 08:30 auto push
COMMAND_COOLDOWN_SECONDS = 60     # Per-group cooldown for manual report/wordcloud

# Rendering
CARD_VIEWPORT_WIDTH = 780
CARD_SCALE_FACTOR = 2
CARD_JPEG_QUALITY = 90

# Wordcloud settings
WORDCLOUD_MIN_MESSAGES = 5
WORDCLOUD_MAX_WORDS = 120


def load_secrets() -> Dict[str, Any]:
    """Load local secrets.json (gitignored). Never hardcode API keys in source files."""
    if not SECRETS_PATH.exists():
        return {}
    try:
        data = json.loads(SECRETS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        logger.warning("Failed to read secrets.json: %s", exc)
        return {}


def get_llm_config() -> Dict[str, Optional[str]]:
    secrets = load_secrets()
    return {
        "api_key": (secrets.get("api_key") or "").strip(),
        "base_url": (secrets.get("base_url") or DEFAULT_LLM_BASE_URL).strip().rstrip("/"),
        "model": (secrets.get("model") or DEFAULT_LLM_MODEL).strip(),
        "proxy": (secrets.get("proxy") or "").strip() or None,
    }
