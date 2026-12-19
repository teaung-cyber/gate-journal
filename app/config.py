import os
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

GATE_API_KEY = os.getenv("GATE_API_KEY", "").strip()
GATE_API_SECRET = os.getenv("GATE_API_SECRET", "").strip()
GATE_HOST = os.getenv("GATE_HOST", "https://api.gateio.ws")
SETTLE = "usdt"

CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-opus-5-5").strip() or "claude-opus-5-5"
TZ = ZoneInfo(os.getenv("TIMEZONE", "Asia/Seoul"))

DB_PATH = Path(os.getenv("DB_PATH", ROOT / "data" / "journal.db"))
