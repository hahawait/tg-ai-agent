import os
from pathlib import Path

MODE = os.environ.get("AGENT_MODE", "demo")
if MODE not in {"demo", "live"}:
    raise ValueError("AGENT_MODE must be demo or live")

DATA = Path(os.environ.get("DATA_DIR", "data")).resolve()
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen3.5:9b-q4_K_M")
MIN_SEND_INTERVAL = max(0, int(os.environ.get("MIN_SEND_INTERVAL_SECONDS", "60")))
SESSION = DATA / "telegram"


def telegram_credentials() -> tuple[int, str]:
    api_id = os.environ.get("TELEGRAM_API_ID", "")
    api_hash = os.environ.get("TELEGRAM_API_HASH", "").strip()
    if not api_id.isdecimal() or not api_hash:
        raise RuntimeError("Укажи TELEGRAM_API_ID и TELEGRAM_API_HASH.")
    return int(api_id), api_hash
