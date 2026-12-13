"""Les six outils exposés au LLM (function calling) et leur dispatch.

Chaque outil renvoie un dict JSON-sérialisable ; les erreurs deviennent {"erreur": ...}
pour que le modèle puisse corriger son appel.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta

from . import metrics, planning

ACTIVITY_LIMIT = 60


_NAMED_DISTANCES_KM = {
    "semi": metrics.HALF_M / 1000, "semi-marathon": metrics.HALF_M / 1000, "half": metrics.HALF_M / 1000,
    "marathon": metrics.MARATHON_M / 1000, "10k": 10.0, "10 km": 10.0, "5k": 5.0, "5 km": 5.0,
}


def _distance_km(value) -> float:
    """Distance en km ; accepte aussi un nom (« semi », « marathon », « 10k »…)."""
    if isinstance(value, str):
        key = value.strip().lower()
        if key in _NAMED_DISTANCES_KM:
            return _NAMED_DISTANCES_KM[key]
        value = float(key.replace("km", "").replace(",", ".").strip())
    return float(value)


class Toolbox:
    def __init__(self, con: sqlite3.Connection, profile: dict, today: date):
        self.con, self.profile, self.today = con, profile, today

    # --- Outils -----------------------------------------------------------------

    def get_weekly_summary(self, weeks: int = 4) -> dict:
        weeks = max(1, min(int(weeks), 52))
        return {"semaines": metrics.weekly_summary(self.con, weeks, self.today),
                "note": "course à pied uniquement ; charge_totale et velo_h incluent toutes les activités"}

    def get_activities(self, start: str | None = None, end: str | None = None, type: str = "Run") -> dict:
        end_d = date.fromisoformat(end) if end else self.today
        start_d = date.fromisoformat(start) if start else end_d - timedelta(days=13)
        kind = (type or "Run").strip().lower()
        if kind in ("run", "course"):
            where, params = metrics.RUN_SQL, []
        elif kind in ("all", "tout", "toutes"):
            where, params = "1 = 1", []
        else:
            where, params = "LOWER(type) = ?", [kind]
        rows = self.con.execute(
            f"SELECT * FROM activities WHERE {where} AND date BETWEEN ? AND ? ORDER BY start DESC LIMIT ?",
            [*params, start_d.isoformat(), end_d.isoformat(), ACTIVITY_LIMIT],
        ).fetchall()
        journal: dict[str, list[str]] = {}
        for j in self.con.execute(
            "SELECT * FROM journal WHERE date BETWEEN ? AND ? ORDER BY id", (start_d.isoformat(), end_d.isoformat())
        ):
            parts = [f"RPE {j['rpe']}" if j["rpe"] else None, j["feeling"],
                     f"douleur {j['pain_zone']} {j['pain_level']}/10" if j["pain_level"] else None]
            journal.setdefault(j["date"], []).append(", ".join(p for p in parts if p))
        return {
            "periode": [start_d.isoformat(), end_d.isoformat()],
            "activites": [
                {
                    "date": r["date"], "nom": r["name"], "type": r["type"],
                    "km": round(r["dist_km"] or 0, 2), "duree": metrics.fmt_time(r["moving_s"] or 0),
                    "allure": metrics.fmt_pace(r["pace_s_km"]), "fc_moy": r["hr_avg"], "fc_max": r["hr_max"],
                    "dplus_m": round(r["dplus_m"] or 0), "charge": r["load"], "rpe": r["rpe"],
                    "trail": bool(r["is_trail"]), "description": r["description"],
                    "journal": journal.get(r["date"]),
                }
                for r in rows
            ],
            "tronque": len(rows) == ACTIVITY_LIMIT,
        }

    def get_load_status(self) -> dict:
        return metrics.load_status(self.con, self.today)

    def get_paces(self, distance_km: float | None = None, time: str | None = None, vdot: float | None = None) -> dict:
        source = None
        if vdot is None and distance_km and time:
            vdot = metrics.vdot(float(distance_km) * 1000, metrics.parse_time(time))
            source = f"{distance_km} km en {time}"
        if vdot is None:
            refs = metrics.reference_performances(self.con, self.today)
            if not refs:
                return {"erreur": "aucune performance de référence : donne distance_km et time, ou vdot"}
            vdot, source = refs[0]["vdot"], f"{refs[0]['nom']} du {refs[0]['date']} ({refs[0]['source']})"
        vdot = float(vdot)
        p = metrics.training_paces(vdot)
        return {
            "vdot": round(vdot, 1),
            "source": source or "VDOT fourni",
            "allures": {
                "E_endurance": f"{metrics.fmt_pace(p['E_endurance'][0])} à {metrics.fmt_pace(p['E_endurance'][1])}",
                "M_marathon": metrics.fmt_pace(p["M_marathon"]),
                "T_seuil": metrics.fmt_pace(p["T_seuil"]),
                "I_intervalles": metrics.fmt_pace(p["I_intervalles"]),
                "R_repetitions": metrics.fmt_pace(p["R_repetitions"]),
            },
            "predictions": {
                "10 km": metrics.fmt_time(metrics.race_time_from_vdot(vdot, 10000)),
                "semi": metrics.fmt_time(metrics.race_time_from_vdot(vdot, metrics.HALF_M)),
                "marathon": metrics.fmt_time(metrics.race_time_from_vdot(vdot, metrics.MARATHON_M)),
            },
        }

    def predict_race(self, ref_distance_km, ref_time: str, target_distance_km) -> dict:
        t1 = metrics.parse_time(ref_time)
        d1, d2 = _distance_km(ref_distance_km), _distance_km(target_distance_km)
        riegel = metrics.riegel(t1, d1, d2)
        by_vdot = metrics.race_time_from_vdot(metrics.vdot(d1 * 1000, t1), d2 * 1000)
        return {
            "reference": f"{d1} km en {metrics.fmt_time(t1)}",
            "cible_km": d2,
            "riegel": {"temps": metrics.fmt_time(riegel), "allure": metrics.fmt_pace(riegel / d2)},
            "vdot_daniels": {"temps": metrics.fmt_time(by_vdot), "allure": metrics.fmt_pace(by_vdot / d2)},
            "note": "estimations qui supposent un entraînement adapté à la distance cible",
        }

    def check_plan(self, plan) -> dict:
        if isinstance(plan, str):
            plan = json.loads(plan)
        return planning.check_plan(self.con, plan, self.profile, self.today)

    # --- Dispatch ---------------------------------------------------------------

    def call(self, name: str, arguments: dict | str | None) -> str:
        if isinstance(arguments, str):
            arguments = json.loads(arguments or "{}")
        func = getattr(self, name, None) if name in TOOL_NAMES else None
        if func is None:
            result = {"erreur": f"outil inconnu {name!r} ; outils : {', '.join(TOOL_NAMES)}"}
        else:
            try:
                result = func(**(arguments or {}))
            except Exception as exc:  # renvoyé au modèle pour qu'il corrige son appel
                result = {"erreur": f"{type(exc).__name__}: {exc}"}
        return json.dumps(result, ensure_ascii=False, default=str)


PLAN_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "semaine": {"type": "string", "description": "lundi de la semaine, AAAA-MM-JJ"},
        "reprise": {"type": "boolean"},
        "seances": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "jour": {"type": "string", "enum": planning.DAYS},
                    "type": {"type": "string", "enum": sorted(planning.ALL_TYPES)},
                    "distance_km": {"type": "number"},
                    "allure": {"type": "string"},
                    "contenu": {"type": "string"},
                    "objectif": {"type": "string"},
                },
                "required": ["jour", "type", "distance_km", "contenu"],
            },
        },
    },
    "required": ["semaine", "seances"],
}


def _fn(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required or []},
    }}


TOOL_SCHEMAS = [
    _fn("get_weekly_summary",
        "Volume de course par semaine (km, sorties, sortie longue, D+, % de temps par zone FC, charge, vélo).",
        {"weeks": {"type": "integer", "description": "nombre de semaines, semaine en cours incluse (défaut 4)"}}),
    _fn("get_activities",
        "Liste des activités sur une période, avec allure, FC, D+, RPE et notes du journal.",
        {"start": {"type": "string", "description": "AAAA-MM-JJ (défaut : 14 jours avant end)"},
         "end": {"type": "string", "description": "AAAA-MM-JJ (défaut : aujourd'hui)"},
         "type": {"type": "string", "description": "Run (défaut), Ride, Walk ou all"}}),
    _fn("get_load_status",
        "Forme (CTL), fatigue (ATL), TSB, ratio de charge 7j/28j, répartition des intensités, dernière douleur.",
        {}),
    _fn("get_paces",
        "VDOT de Daniels, allures d'entraînement E/M/T/I/R et prédictions. Sans argument : depuis la meilleure performance de référence récente.",
        {"distance_km": {"type": "number"}, "time": {"type": "string", "description": "h:mm:ss ou mm:ss"},
         "vdot": {"type": "number"}}),
    _fn("predict_race",
        "Prédit un chrono sur une distance cible à partir d'une performance (Riegel et VDOT). "
        "Distances en km ou par leur nom : \"semi\" (21,0975 km), \"marathon\" (42,195 km), \"10k\", \"5k\".",
        {"ref_distance_km": {"type": ["number", "string"], "description": "km, ou semi / marathon / 10k / 5k"},
         "ref_time": {"type": "string", "description": "h:mm:ss"},
         "target_distance_km": {"type": ["number", "string"], "description": "km, ou semi / marathon / 10k / 5k"}},
        ["ref_distance_km", "ref_time", "target_distance_km"]),
    _fn("check_plan",
        "Vérifie une semaine d'entraînement proposée (progression du volume, qualité, sortie longue, charge, disponibilités, douleurs). Renvoie les règles violées.",
        {"plan": PLAN_JSON_SCHEMA}, ["plan"]),
]
TOOL_NAMES = [t["function"]["name"] for t in TOOL_SCHEMAS]
