"""Fiche athlète compacte injectée dans le prompt système (500–1 000 tokens)."""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from . import metrics, profile as profile_mod


def _goal_lines(profile: dict, today: date, ref: dict | None) -> list[str]:
    lines = []
    for g in profile_mod.goals(profile):
        d = g["date_parsed"]
        when = f"le {d.isoformat()} (dans {(d - today).days} jours)" if d else f"date à confirmer ({g.get('date')})"
        line = f"- {g.get('name')} : objectif {g.get('target')} {when}, priorité {g.get('priority', '?')}"
        dist = g.get("distance_km")
        if dist and g.get("target"):
            line += f", allure cible {metrics.fmt_pace(metrics.parse_time(g['target']) / dist)}"
            if ref:
                pred = metrics.race_time_from_vdot(ref["vdot"], dist * 1000)
                line += f", prédiction actuelle {metrics.fmt_time(pred)} (VDOT {ref['vdot']})"
        lines.append(line)
    return lines


def build(con: sqlite3.Connection, profile: dict, today: date) -> str:
    a = profile.get("athlete") or {}
    avail = profile.get("availability") or {}
    history = profile.get("history") or {}
    refs = metrics.reference_performances(con, today)
    ref = refs[0] if refs else None

    out = [f"## Profil (au {today.isoformat()})"]
    out += _goal_lines(profile, today, ref)
    out.append(
        f"Seuils : allure seuil {a.get('threshold_pace', '?')}, FC seuil {a.get('lthr', '?')}, "
        f"FC max {a.get('hr_max', '?')}, FC repos {a.get('resting_hr', '?')}."
    )
    if avail.get("days") or avail.get("runs_per_week_max"):
        out.append(
            f"Disponibilités : jours {', '.join(avail.get('days') or ['?'])}, "
            f"{avail.get('runs_per_week_max') or '?'} sorties max, sortie longue le {avail.get('long_run_day') or '?'}, "
            f"{avail.get('max_weekday_minutes') or '?'} min max en semaine."
        )
    else:
        out.append("Disponibilités : NON RENSEIGNÉES (à demander avant de planifier).")
    injuries = history.get("injuries") or []
    out.append(
        "Blessures : " + ("; ".join(f"{i.get('date', '?')} {i.get('zone', '?')} {i.get('notes', '')}".strip() for i in injuries)
                         if injuries else "aucune renseignée (ne pas en conclure qu'il n'y en a pas eu).")
    )
    if history.get("notes"):
        out.append(f"Historique : {history['notes']}")
    for p in profile.get("preferences") or []:
        out.append(f"Préférence : {p}")
    if profile.get("macro_plan"):
        phases = " → ".join(str(p.get("phase")) for p in profile["macro_plan"])
        out.append(f"Macro-plan : {phases}")

    out.append("")
    out.append("## 4 dernières semaines (course à pied, semaines du lundi)")
    for w in metrics.weekly_summary(con, 4, today):
        flag = " (en cours)" if w["en_cours"] else ""
        zones = f", {w['pct_z1_z2']} % du temps en Z1–Z2" if w["pct_z1_z2"] is not None else ""
        out.append(
            f"- sem. {w['semaine']}{flag} : {w['km']} km, {w['sorties']} sorties, longue {w['longue_km']} km, "
            f"D+ {w['dplus_m']} m{zones}, vélo {w['velo_h']} h"
        )

    ls = metrics.load_status(con, today)
    out.append(
        f"Charge : CTL {ls['ctl_forme']}, ATL {ls['atl_fatigue']}, TSB {ls['tsb']}, "
        f"ratio 7j/28j {ls['ratio_7j_28j']} (valeurs intervals.icu du {ls['valeurs_du']})."
    )
    i28 = ls["intensite_28j"]
    if i28["pct_z1_z2"] is not None:
        out.append(
            f"Intensité sur les 28 derniers jours (à citer pour toute question sur 28 jours) : "
            f"{i28['pct_z1_z2']} % Z1–Z2, {i28['pct_z3']} % Z3, {i28['pct_z4_plus']} % Z4+."
        )
    if refs:
        out.append("Performances de référence (120 derniers jours) :")
        for r in refs[:3]:
            out.append(f"- {r['date']} {r['nom']} : {r['distance_km']} km en {r['temps']}, VDOT {r['vdot']} ({r['source']})")

    pain = ls["derniere_douleur"]
    if pain:
        out.append(f"Dernière douleur signalée : {pain['zone']} {pain['niveau']}/10 le {pain['date']} (il y a {pain['jours_depuis']} jours).")
    since = (today - timedelta(days=7)).isoformat()
    for j in con.execute("SELECT * FROM journal WHERE date >= ? ORDER BY date", (since,)):
        parts = [f"RPE {j['rpe']}" if j["rpe"] else None, j["feeling"],
                 f"douleur {j['pain_zone']} {j['pain_level']}/10" if j["pain_level"] else None,
                 f"sommeil {j['sleep_h']} h" if j["sleep_h"] else None]
        out.append(f"Journal {j['date']} : " + ", ".join(p for p in parts if p))

    out.append(
        f"Qualité des données : {ls['entrees_journal_28j']} entrées de journal et "
        f"{ls['courses_avec_rpe_28j']}/{ls['courses_28j']} courses avec RPE sur 28 jours."
    )
    last_plan = con.execute("SELECT week_start, status FROM plans ORDER BY id DESC LIMIT 1").fetchone()
    if last_plan:
        out.append(f"Dernier plan : semaine du {last_plan['week_start']}, statut {last_plan['status']}.")
    return "\n".join(out)
