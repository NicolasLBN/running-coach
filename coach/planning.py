"""Contrôle d'une semaine proposée (check_plan) et export calendrier.

Format d'une semaine (c'est aussi ce que le LLM doit produire) :
{
  "semaine": "2026-12-14",            # lundi
  "reprise": false,                   # true = semaine de reprise, pas de règle des +10 %
  "seances": [
    {"jour": "mardi", "type": "seuil", "distance_km": 12,
     "allure": "4:25/km", "contenu": "3 x 10 min seuil, récup 2 min", "objectif": "..."}
  ]
}
"""
from __future__ import annotations

import sqlite3
import unicodedata
from datetime import date, timedelta

from . import metrics, profile as profile_mod

DAYS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
QUALITY_TYPES = {"seuil", "tempo", "vma", "fractionne", "intervalles", "allure_specifique", "cotes", "course", "test"}
LONG_TYPES = {"longue"}
EASY_TYPES = {"endurance", "recuperation", "footing", "repos", "velo", "renforcement"}
NON_RUN_TYPES = {"repos", "velo", "renforcement"}
ALL_TYPES = QUALITY_TYPES | LONG_TYPES | EASY_TYPES


def _norm(text) -> str:
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return text.strip().lower().replace(" ", "_").replace("-", "_")


def next_monday(today: date) -> date:
    return today + timedelta(days=7 - today.weekday())


def _day_index(session: dict, monday: date) -> int | None:
    if session.get("date"):
        try:
            return (date.fromisoformat(str(session["date"])) - monday).days
        except ValueError:
            return None
    day = _norm(session.get("jour"))
    return DAYS.index(day) if day in DAYS else None


def check_plan(con: sqlite3.Connection, plan: dict, profile: dict, today: date) -> dict:
    """Renvoie {"ok", "violations", "resume"} ; ok = aucune règle violée."""
    rules = profile_mod.rules(profile)
    violations: list[str] = []

    try:
        monday = date.fromisoformat(str(plan.get("semaine"))) if plan.get("semaine") else next_monday(today)
    except ValueError:
        return {"ok": False, "violations": [f"semaine invalide : {plan.get('semaine')!r} (format AAAA-MM-JJ)"], "resume": {}}
    if monday.weekday() != 0:
        violations.append(f"la semaine doit commencer un lundi ({monday} est un {DAYS[monday.weekday()]})")
        monday = metrics.week_start(monday)

    sessions = plan.get("seances") or []
    if not isinstance(sessions, list) or not sessions:
        return {"ok": False, "violations": ["aucune séance dans le plan"], "resume": {}}

    parsed = []
    for i, s in enumerate(sessions, start=1):
        kind = _norm(s.get("type"))
        idx = _day_index(s, monday)
        try:
            km = float(s.get("distance_km") or 0)
        except (TypeError, ValueError):
            km = -1
        if kind not in ALL_TYPES:
            violations.append(f"séance {i} : type inconnu {s.get('type')!r} (types : {', '.join(sorted(ALL_TYPES))})")
        if idx is None or not 0 <= idx <= 6:
            violations.append(f"séance {i} : jour invalide {s.get('jour') or s.get('date')!r}")
        if km < 0 or (kind not in NON_RUN_TYPES and km == 0):
            violations.append(f"séance {i} : distance invalide {s.get('distance_km')!r}")
        parsed.append({"kind": kind, "idx": idx, "km": max(km, 0)})

    runs = [p for p in parsed if p["kind"] not in NON_RUN_TYPES]
    total_km = round(sum(p["km"] for p in runs), 1)
    quality = [p for p in runs if p["kind"] in QUALITY_TYPES]
    longs = [p for p in runs if p["kind"] in LONG_TYPES]
    long_km = max((p["km"] for p in runs), default=0)

    # 1. Progression du volume, par rapport aux 3 dernières semaines COMPLÈTES : quand on planifie
    # la semaine prochaine un mercredi, la semaine en cours (incomplète) ne compte pas.
    anchor = min(monday, metrics.week_start(today))
    prev3 = [metrics.week_stats(con, anchor - timedelta(weeks=k))["km"] for k in (1, 2, 3)]
    baseline = round(sum(prev3) / 3, 1)
    limit = round(baseline * (1 + rules["max_increase"]), 1)
    if not plan.get("reprise") and baseline > 0 and total_km > limit:
        violations.append(
            f"volume {total_km} km > {limit} km (moyenne des 3 semaines précédentes {baseline} km "
            f"+ {round(rules['max_increase'] * 100)} %)"
        )

    # 2. Qualité : nombre et jours durs consécutifs
    if len(quality) > rules["max_quality"]:
        violations.append(f"{len(quality)} séances de qualité > {rules['max_quality']} autorisées")
    hard_days = sorted({p["idx"] for p in quality + longs if p["idx"] is not None})
    for a, b in zip(hard_days, hard_days[1:]):
        if b - a == 1:
            violations.append(f"deux jours durs d'affilée : {DAYS[a]} et {DAYS[b]}")

    # 3. Part de la sortie longue
    if total_km > 0 and long_km / total_km > rules["long_max_share"]:
        violations.append(
            f"sortie la plus longue {long_km} km = {round(100 * long_km / total_km)} % du volume "
            f"(max {round(rules['long_max_share'] * 100)} %)"
        )

    # 4. Ratio de charge projeté (en km) : semaine / moyenne des 4 semaines qui l'incluent
    chronic = (sum(prev3) + total_km) / 4
    acwr = round(total_km / chronic, 2) if chronic else None
    if acwr and not plan.get("reprise") and acwr > rules["acwr_max"]:
        violations.append(f"ratio de charge projeté {acwr} > {rules['acwr_max']}")

    # 5. Disponibilités
    avail = profile.get("availability") or {}
    allowed = [_norm(d) for d in (avail.get("days") or [])]
    if allowed:
        for p in runs:
            if p["idx"] is not None and DAYS[p["idx"]] not in allowed:
                violations.append(f"séance le {DAYS[p['idx']]}, jour non disponible ({', '.join(allowed)})")
    max_runs = avail.get("runs_per_week_max")
    if max_runs and len(runs) > max_runs:
        violations.append(f"{len(runs)} sorties > {max_runs} sorties maximum par semaine")

    # 6. Douleur récente
    pain = metrics.max_pain_since(con, today - timedelta(days=7), today)
    if pain >= rules["pain_block_level"] and quality:
        violations.append(f"douleur {pain}/10 dans le journal des 7 derniers jours : aucune séance de qualité")

    return {
        "ok": not violations,
        "violations": violations,
        "resume": {
            "semaine": monday.isoformat(), "km": total_km, "sorties": len(runs),
            "qualite": len(quality), "longue_km": long_km,
            "moyenne_3_semaines_km": baseline, "ratio_charge_projete": acwr,
            "douleur_max_7j": pain,
        },
    }


def to_ics(plan: dict, plan_id: int | None = None) -> str:
    """Semaine validée → fichier iCalendar (événements sur la journée)."""
    monday = date.fromisoformat(plan["semaine"])
    stamp = date.today().strftime("%Y%m%dT000000Z")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//coach-running//FR", "CALSCALE:GREGORIAN"]

    def esc(text: str) -> str:
        return str(text).replace("\\", "\\\\").replace(";", r"\;").replace(",", r"\,").replace("\n", r"\n")

    for i, s in enumerate(plan.get("seances") or []):
        idx = _day_index(s, monday)
        if idx is None or _norm(s.get("type")) == "repos":
            continue
        day = monday + timedelta(days=idx)
        title = f"{str(s.get('type', '')).capitalize()} {s.get('distance_km', '')} km"
        if s.get("allure"):
            title += f" @ {s['allure']}"
        desc = " — ".join(x for x in (s.get("contenu"), s.get("objectif")) if x)
        lines += [
            "BEGIN:VEVENT",
            f"UID:coach-{plan_id or 0}-{day.isoformat()}-{i}@coach-running",
            f"DTSTAMP:{stamp}",
            f"DTSTART;VALUE=DATE:{day.strftime('%Y%m%d')}",
            f"DTEND;VALUE=DATE:{(day + timedelta(days=1)).strftime('%Y%m%d')}",
            f"SUMMARY:{esc(title)}",
            f"DESCRIPTION:{esc(desc)}",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"
