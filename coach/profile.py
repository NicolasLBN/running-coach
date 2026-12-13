"""Lecture de profile.yaml : ce que le coach sait de toi en dehors des chiffres."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import yaml

from . import config

DEFAULT_RULES = {
    "max_increase": 0.10,       # volume ≤ moyenne des 3 semaines précédentes + 10 %
    "max_quality": 2,           # séances de qualité par semaine
    "long_max_share": 0.35,     # sortie longue ≤ 35 % du volume
    "acwr_max": 1.3,            # ratio km semaine / moyenne 4 semaines
    "pain_block_level": 4,      # douleur ≥ 4/10 sur 7 jours : pas de qualité
}


def load(path: Path | str | None = None) -> dict:
    path = Path(path or config.PROFILE_PATH)
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def rules(profile: dict) -> dict:
    return {**DEFAULT_RULES, **(profile.get("rules") or {})}


def parse_date(value) -> date | None:
    """Date ISO, ou None si elle reste à confirmer (ex. « 2027-01-XX »)."""
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def goals(profile: dict) -> list[dict]:
    out = []
    for g in profile.get("goals") or []:
        out.append({**g, "date_parsed": parse_date(g.get("date"))})
    return out
