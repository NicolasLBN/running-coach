"""Import des activités intervals.icu (export CSV ou API) dans SQLite, sans doublon."""
from __future__ import annotations

import base64
import csv
import json
import sqlite3
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

RUN_TYPES = ("Run", "TrailRun", "VirtualRun")
TRAIL_DPLUS_PER_KM = 20.0  # au-delà : sortie trail, exclue des analyses d'allure
SUSPECT_PACE_S_KM = 180.0  # course plus rapide que 3:00/km : sans doute du vélo enregistré en course

FIELDS = (
    "id", "start", "date", "type", "name", "dist_km", "moving_s", "elapsed_s", "dplus_m",
    "hr_avg", "hr_max", "cadence", "load", "ctl", "atl", "rpe", "race",
    "z1_s", "z2_s", "z3_s", "z4_s", "z5_s", "z6_s", "z7_s",
    "pace_s_km", "dplus_per_km", "is_trail", "suspect", "description",
)


def _num(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value) -> int | None:
    n = _num(value)
    return None if n is None else int(round(n))


def _bool(value) -> int:
    return 1 if str(value).strip().lower() in ("true", "1") else 0


def parse_activity(raw: dict) -> dict | None:
    """Normalise une activité (ligne CSV ou objet JSON de l'API) ; None si inexploitable."""
    act_id = str(raw.get("id") or "").strip()
    start = str(raw.get("start_date_local") or "").strip()
    if not act_id or len(start) < 10:
        return None
    dist_m = _num(raw.get("distance")) or 0.0
    dist_km = dist_m / 1000
    moving = _int(raw.get("moving_time"))
    dplus = _num(raw.get("total_elevation_gain"))

    # Zones FC : colonnes hr_z1_secs… dans le CSV, liste icu_hr_zone_times dans l'API.
    zones = [_int(raw.get(f"hr_z{i}_secs")) for i in range(1, 8)]
    api_zones = raw.get("icu_hr_zone_times")
    if all(z is None for z in zones) and isinstance(api_zones, list):
        zones = [_int(z) for z in api_zones[:7]] + [None] * (7 - len(api_zones[:7]))

    act_type = str(raw.get("type") or "").strip()
    dplus_per_km = (dplus / dist_km) if (dplus is not None and dist_km > 0.5) else None
    pace = (moving / dist_km) if (moving and dist_km > 0.2) else None
    row = {
        "id": act_id,
        "start": start[:19],
        "date": start[:10],
        "type": act_type,
        "name": raw.get("name") or "",
        "dist_km": round(dist_km, 3),
        "moving_s": moving,
        "elapsed_s": _int(raw.get("elapsed_time")),
        "dplus_m": dplus,
        "hr_avg": _num(raw.get("average_heartrate")),
        "hr_max": _num(raw.get("max_heartrate")),
        "cadence": _num(raw.get("average_cadence")),
        "load": _num(raw.get("icu_training_load")),
        "ctl": _num(raw.get("icu_fitness") or raw.get("icu_ctl")),
        "atl": _num(raw.get("icu_fatigue") or raw.get("icu_atl")),
        "rpe": _num(raw.get("icu_rpe")),
        "race": _bool(raw.get("race")),
        "pace_s_km": pace,
        "dplus_per_km": dplus_per_km,
        "is_trail": int(act_type == "TrailRun" or (dplus_per_km or 0) > TRAIL_DPLUS_PER_KM),
        "suspect": int(act_type in RUN_TYPES and pace is not None and pace < SUSPECT_PACE_S_KM),
        "description": (raw.get("description") or "").strip() or None,
    }
    for i, z in enumerate(zones, start=1):
        row[f"z{i}_s"] = z
    return row


def upsert(con: sqlite3.Connection, activities: list[dict]) -> dict:
    """Insère ou met à jour par id. Renvoie le nombre d'ajouts et de mises à jour."""
    existing = {r[0] for r in con.execute("SELECT id FROM activities")}
    added = updated = 0
    placeholders = ", ".join("?" for _ in FIELDS)
    for act in activities:
        if act["id"] in existing:
            updated += 1
        else:
            added += 1
            existing.add(act["id"])
        con.execute(
            f"INSERT OR REPLACE INTO activities ({', '.join(FIELDS)}) VALUES ({placeholders})",
            [act[f] for f in FIELDS],
        )
    con.commit()
    total = con.execute("SELECT COUNT(*) FROM activities").fetchone()[0]
    return {"ajoutees": added, "mises_a_jour": updated, "total": total}


def ingest_csv(con: sqlite3.Connection, csv_path: Path | str) -> dict:
    with open(csv_path, encoding="utf-8-sig", newline="") as f:
        rows = [parse_activity(r) for r in csv.DictReader(f)]
    return upsert(con, [r for r in rows if r])


def fetch_api(athlete_id: str, api_key: str, oldest: date, newest: date) -> list[dict]:
    """Activités via l'API intervals.icu (authentification basique, utilisateur API_KEY).

    Non testé contre le vrai service : vérifier les noms de champs avec la doc de l'API.
    """
    query = urllib.parse.urlencode({"oldest": oldest.isoformat(), "newest": newest.isoformat()})
    url = f"https://intervals.icu/api/v1/athlete/{athlete_id}/activities?{query}"
    token = base64.b64encode(f"API_KEY:{api_key}".encode()).decode()
    req = urllib.request.Request(url, headers={"Authorization": f"Basic {token}", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def sync_api(con: sqlite3.Connection, athlete_id: str, api_key: str, oldest: date, newest: date) -> dict:
    raw = fetch_api(athlete_id, api_key, oldest, newest)
    rows = [parse_activity(r) for r in raw]
    return upsert(con, [r for r in rows if r])
