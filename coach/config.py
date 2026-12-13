"""Configuration : chemins et réglages, surchargeables par variables d'environnement ou par `.env`."""
from __future__ import annotations

import os
from datetime import date
from pathlib import Path

ROOT = Path(os.environ.get("COACH_HOME", Path(__file__).resolve().parents[1]))


def _load_dotenv(path: Path) -> None:
    """Charge un fichier .env simple (CLE=valeur) sans écraser l'environnement existant."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(ROOT / ".env")


def _path(var: str, default: Path) -> Path:
    value = os.environ.get(var)
    return Path(value).expanduser() if value else default


DB_PATH = _path("COACH_DB", ROOT / "coach.db")
PROFILE_PATH = _path("COACH_PROFILE", ROOT / "profile.yaml")
SCHEMA_PATH = ROOT / "schema.sql"
PROMPT_PATH = ROOT / "prompts" / "system.md"

MODEL = os.environ.get("COACH_MODEL", "qwen3:8b")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434").rstrip("/")
NUM_CTX = int(os.environ.get("COACH_NUM_CTX", "12288"))
UI_TOKEN = os.environ.get("COACH_UI_TOKEN", "")  # jeton de l'interface en mode --lan (sinon .ui_token)

INTERVALS_ATHLETE_ID = os.environ.get("INTERVALS_ATHLETE_ID", "")
INTERVALS_API_KEY = os.environ.get("INTERVALS_API_KEY", "")


def default_csv() -> Path | None:
    """Le CSV indiqué par COACH_CSV, sinon le plus récent *_activities.csv du dossier."""
    if os.environ.get("COACH_CSV"):
        return Path(os.environ["COACH_CSV"]).expanduser()
    candidates = sorted(ROOT.glob("*activities*.csv"), key=lambda p: p.stat().st_mtime)
    return candidates[-1] if candidates else None


def today() -> date:
    """Date du jour, ou COACH_TODAY (AAAA-MM-JJ) pour rejouer une situation passée."""
    forced = os.environ.get("COACH_TODAY")
    return date.fromisoformat(forced) if forced else date.today()
