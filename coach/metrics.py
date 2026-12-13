"""Calculs déterministes : volumes, charge, intensités, VDOT (Daniels), Riegel.

Aucune IA ici : tout est testable (voir tests/test_metrics.py).
"""
from __future__ import annotations

import math
import sqlite3
from datetime import date, timedelta
from statistics import median

from .ingest import RUN_TYPES

# Courses à pied fiables : les activités « suspectes » (vélo enregistré en course) sont exclues.
RUN_SQL = "type IN ({}) AND suspect = 0".format(", ".join(f"'{t}'" for t in RUN_TYPES))
MARATHON_M = 42195.0
HALF_M = 21097.5


# --- Formats -----------------------------------------------------------------

def parse_time(text: str) -> int:
    """'1:29:59' ou '42:10' ou '3600' → secondes."""
    parts = [float(p) for p in str(text).strip().split(":")]
    seconds = 0.0
    for p in parts:
        seconds = seconds * 60 + p
    return int(round(seconds))


def fmt_time(seconds: float) -> str:
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_pace(sec_per_km: float | None) -> str | None:
    if not sec_per_km:
        return None
    s = int(round(sec_per_km))
    return f"{s // 60}:{s % 60:02d}/km"


def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


# --- Volumes et intensités ------------------------------------------------------

def _zone_split(rows) -> dict:
    """Répartition du temps par zone FC intervals.icu : Z1–Z2 facile, Z3 tempo, Z4+ seuil et au-delà."""
    z = [sum((r[f"z{i}_s"] or 0) for r in rows) for i in range(1, 8)]
    total = sum(z)
    if not total:
        return {"pct_z1_z2": None, "pct_z3": None, "pct_z4_plus": None}
    return {
        "pct_z1_z2": round(100 * (z[0] + z[1]) / total),
        "pct_z3": round(100 * z[2] / total),
        "pct_z4_plus": round(100 * sum(z[3:]) / total),
    }


def runs_between(con: sqlite3.Connection, start: date, end: date) -> list[sqlite3.Row]:
    """Courses à pied entre deux dates incluses."""
    return con.execute(
        f"SELECT * FROM activities WHERE {RUN_SQL} AND date BETWEEN ? AND ? ORDER BY start",
        (start.isoformat(), end.isoformat()),
    ).fetchall()


def week_stats(con: sqlite3.Connection, monday: date, today: date | None = None) -> dict:
    sunday = monday + timedelta(days=6)
    runs = runs_between(con, monday, sunday)
    all_load = con.execute(
        "SELECT COALESCE(SUM(load), 0), COALESCE(SUM(CASE WHEN type LIKE '%Ride%' THEN moving_s END), 0) "
        "FROM activities WHERE date BETWEEN ? AND ?",
        (monday.isoformat(), sunday.isoformat()),
    ).fetchone()
    return {
        "semaine": monday.isoformat(),
        "en_cours": bool(today and monday <= today <= sunday),
        "km": round(sum(r["dist_km"] or 0 for r in runs), 1),
        "sorties": len(runs),
        "duree": fmt_time(sum(r["moving_s"] or 0 for r in runs)),
        "dplus_m": round(sum(r["dplus_m"] or 0 for r in runs)),
        "longue_km": round(max((r["dist_km"] or 0 for r in runs), default=0), 1),
        "charge_totale": round(all_load[0]),
        "velo_h": round(all_load[1] / 3600, 1),
        **_zone_split(runs),
    }


def weekly_summary(con: sqlite3.Connection, weeks: int = 4, until: date | None = None) -> list[dict]:
    """Les `weeks` dernières semaines (lundi→dimanche), la plus ancienne d'abord, semaine en cours incluse."""
    until = until or date.today()
    last = week_start(until)
    return [week_stats(con, last - timedelta(weeks=k), until) for k in range(weeks - 1, -1, -1)]


# --- Charge -------------------------------------------------------------------

def load_status(con: sqlite3.Connection, on: date | None = None) -> dict:
    """Forme (CTL), fatigue (ATL), TSB, ratio de charge 7j/28j (toutes activités), douleurs récentes."""
    on = on or date.today()
    last = con.execute(
        "SELECT date, ctl, atl FROM activities WHERE date <= ? AND ctl IS NOT NULL ORDER BY start DESC LIMIT 1",
        (on.isoformat(),),
    ).fetchone()

    def load_sum(days: int) -> float:
        start = on - timedelta(days=days - 1)
        return con.execute(
            "SELECT COALESCE(SUM(load), 0) FROM activities WHERE date BETWEEN ? AND ?",
            (start.isoformat(), on.isoformat()),
        ).fetchone()[0]

    acute, chronic28 = load_sum(7), load_sum(28)
    acwr = round(acute / (chronic28 / 4), 2) if chronic28 else None

    runs7 = runs_between(con, on - timedelta(days=6), on)
    runs28 = runs_between(con, on - timedelta(days=27), on)

    pain = con.execute(
        "SELECT date, pain_zone, pain_level FROM journal WHERE pain_level >= 1 AND date <= ? "
        "ORDER BY date DESC, id DESC LIMIT 1",
        (on.isoformat(),),
    ).fetchone()
    journal_28 = con.execute(
        "SELECT COUNT(*) FROM journal WHERE date BETWEEN ? AND ?",
        ((on - timedelta(days=27)).isoformat(), on.isoformat()),
    ).fetchone()[0]
    rpe_28 = sum(1 for r in runs28 if r["rpe"] is not None)

    return {
        "au": on.isoformat(),
        "valeurs_du": last["date"] if last else None,
        "ctl_forme": round(last["ctl"], 1) if last else None,
        "atl_fatigue": round(last["atl"], 1) if last else None,
        "tsb": round(last["ctl"] - last["atl"], 1) if last else None,
        "charge_7j": round(acute),
        "charge_28j": round(chronic28),
        "ratio_7j_28j": acwr,
        "intensite_7j": _zone_split(runs7),
        "intensite_28j": _zone_split(runs28),
        "derniere_douleur": (
            {"date": pain["date"], "zone": pain["pain_zone"], "niveau": pain["pain_level"],
             "jours_depuis": (on - date.fromisoformat(pain["date"])).days}
            if pain else None
        ),
        "entrees_journal_28j": journal_28,
        "courses_avec_rpe_28j": rpe_28,
        "courses_28j": len(runs28),
    }


def max_pain_since(con: sqlite3.Connection, since: date, until: date) -> int:
    row = con.execute(
        "SELECT MAX(pain_level) FROM journal WHERE date BETWEEN ? AND ?",
        (since.isoformat(), until.isoformat()),
    ).fetchone()
    return row[0] or 0


# --- VDOT (Daniels & Gilbert) et Riegel -------------------------------------------

def _vo2(v_m_min: float) -> float:
    return -4.60 + 0.182258 * v_m_min + 0.000104 * v_m_min ** 2


def _pct_vo2max(t_min: float) -> float:
    return 0.8 + 0.1894393 * math.exp(-0.012778 * t_min) + 0.2989558 * math.exp(-0.1932605 * t_min)


def vdot(dist_m: float, time_s: float) -> float:
    t = time_s / 60
    return _vo2(dist_m / t) / _pct_vo2max(t)


def _velocity_for_vo2(vo2: float) -> float:
    """Vitesse (m/min) dont le coût en oxygène vaut `vo2` (racine positive de la quadratique)."""
    a, b, c = 0.000104, 0.182258, -4.60 - vo2
    return (-b + math.sqrt(b * b - 4 * a * c)) / (2 * a)


def race_time_from_vdot(v: float, dist_m: float) -> float:
    """Chrono (s) prédit sur `dist_m` pour un VDOT donné (bissection)."""
    lo, hi = 60.0, 3600.0 * 12
    for _ in range(100):
        mid = (lo + hi) / 2
        if vdot(dist_m, mid) > v:  # trop rapide pour ce VDOT
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def _pace_at(v: float, fraction: float) -> float:
    """Allure (s/km) correspondant à `fraction` du VDOT."""
    return 60000 / _velocity_for_vo2(v * fraction)


def training_paces(v: float) -> dict:
    """Allures d'entraînement de Daniels (approximation par % du VDOT), en s/km."""
    return {
        "E_endurance": (_pace_at(v, 0.62), _pace_at(v, 0.74)),
        "M_marathon": race_time_from_vdot(v, MARATHON_M) / (MARATHON_M / 1000),
        "T_seuil": _pace_at(v, 0.88),
        "I_intervalles": _pace_at(v, 0.975),
        "R_repetitions": _pace_at(v, 1.055),
    }


def riegel(t1_s: float, d1_km: float, d2_km: float, exponent: float = 1.06) -> float:
    return t1_s * (d2_km / d1_km) ** exponent


# --- Performances de référence ------------------------------------------------------

def reference_performances(con: sqlite3.Connection, on: date | None = None, days: int = 120) -> list[dict]:
    """Meilleures performances récentes : table races, puis meilleure sortie route ≥ 5 km.

    Triées par VDOT décroissant. Une sortie d'entraînement sous-estime le niveau.
    """
    on = on or date.today()
    since = (on - timedelta(days=days)).isoformat()
    perfs = []
    for r in con.execute(
        "SELECT * FROM races WHERE date BETWEEN ? AND ? ORDER BY date DESC", (since, on.isoformat())
    ):
        perfs.append({
            "date": r["date"], "nom": r["name"], "distance_km": r["dist_km"], "temps": fmt_time(r["time_s"]),
            "source": "course" if r["is_race"] else "test / sortie de référence",
            "vdot": round(vdot(r["dist_km"] * 1000, r["time_s"]), 1), "notes": r["notes"],
        })
    best = None
    for r in con.execute(
        f"SELECT * FROM activities WHERE {RUN_SQL} AND is_trail = 0 AND dist_km >= 5 AND moving_s > 0 "
        "AND date BETWEEN ? AND ?",
        (since, on.isoformat()),
    ):
        v = vdot(r["dist_km"] * 1000, r["moving_s"])
        if best is None or v > best[0]:
            best = (v, r)
    if best:
        v, r = best
        perfs.append({
            "date": r["date"], "nom": r["name"], "distance_km": round(r["dist_km"], 2),
            "temps": fmt_time(r["moving_s"]), "source": "meilleure sortie d'entraînement (temps en mouvement)",
            "vdot": round(v, 1), "notes": None,
        })
    return sorted(perfs, key=lambda p: -p["vdot"])


def aerobic_efficiency(con: sqlite3.Connection, hr_lo: float = 140, hr_hi: float = 148,
                       on: date | None = None, months: int = 6) -> list[dict]:
    """Allure médiane par mois sur les sorties route faciles (5–16 km) avec FC moyenne dans [hr_lo, hr_hi]."""
    on = on or date.today()
    since = (on - timedelta(days=31 * months)).isoformat()
    by_month: dict[str, list[float]] = {}
    for r in con.execute(
        f"SELECT date, pace_s_km FROM activities WHERE {RUN_SQL} AND is_trail = 0 "
        "AND dist_km BETWEEN 5 AND 16 AND hr_avg BETWEEN ? AND ? AND date BETWEEN ? AND ?",
        (hr_lo, hr_hi, since, on.isoformat()),
    ):
        by_month.setdefault(r["date"][:7], []).append(r["pace_s_km"])
    return [
        {"mois": m, "sorties": len(p), "allure_mediane": fmt_pace(median(p))}
        for m, p in sorted(by_month.items())
    ]
