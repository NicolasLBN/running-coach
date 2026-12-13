"""Connexion SQLite : crée les tables au besoin."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from . import config


def connect(path: Path | str | None = None, check_same_thread: bool = True) -> sqlite3.Connection:
    con = sqlite3.connect(str(path or config.DB_PATH), check_same_thread=check_same_thread)
    con.row_factory = sqlite3.Row
    con.executescript(config.SCHEMA_PATH.read_text(encoding="utf-8"))
    return con
