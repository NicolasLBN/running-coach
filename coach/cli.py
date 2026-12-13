"""CLI du coach : sync | log | race | report | card | paces | predict | check | plan | plans | ask | eval | ui."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path

from . import athlete_card, config, db, ingest, metrics, planning, profile as profile_mod
from .tools import Toolbox


def _ctx():
    return db.connect(), profile_mod.load(), config.today()


def _print_json(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


# --- Données -------------------------------------------------------------------

def cmd_sync(args) -> None:
    con = db.connect()
    if args.api:
        if not (config.INTERVALS_ATHLETE_ID and config.INTERVALS_API_KEY):
            sys.exit("INTERVALS_ATHLETE_ID et INTERVALS_API_KEY manquent dans .env (voir .env.example).")
        newest = config.today()
        stats = ingest.sync_api(con, config.INTERVALS_ATHLETE_ID, config.INTERVALS_API_KEY,
                                newest - timedelta(days=args.days), newest)
    else:
        path = Path(args.csv) if args.csv else config.default_csv()
        if not path or not path.exists():
            sys.exit("Aucun CSV trouvé : passe --csv CHEMIN ou définis COACH_CSV.")
        stats = ingest.ingest_csv(con, path)
        print(f"Source : {path.name}")
    suspects = con.execute(
        "SELECT date, name, dist_km, pace_s_km FROM activities WHERE suspect = 1 ORDER BY date"
    ).fetchall()
    print(f"{stats['ajoutees']} activités ajoutées, {stats['mises_a_jour']} mises à jour, {stats['total']} au total.")
    if suspects:
        print(f"{len(suspects)} « courses » plus rapides que 3:00/km, exclues des stats (vélo mal typé ?) :")
        for s in suspects:
            print(f"  {s['date']} {s['name']} {s['dist_km']:.1f} km à {metrics.fmt_pace(s['pace_s_km'])}")


def cmd_log(args) -> None:
    con = db.connect()
    pain_zone = pain_level = None
    if args.douleur:
        zone, _, level = args.douleur.rpartition(":")
        pain_zone, pain_level = (zone or args.douleur).strip(), int(level) if level.strip().isdigit() else None
        if pain_level is None:
            sys.exit("Format de --douleur : « zone:niveau », ex. « mollet droit:2 ».")
    day = args.date or config.today().isoformat()
    con.execute(
        "INSERT INTO journal (date, rpe, feeling, pain_zone, pain_level, sleep_h) VALUES (?, ?, ?, ?, ?, ?)",
        (day, args.rpe, " ".join(args.texte) or None, pain_zone, pain_level, args.sommeil),
    )
    con.commit()
    print(f"Journal du {day} enregistré.")


def cmd_race(args) -> None:
    con = db.connect()
    if args.action == "add":
        if not all([args.date, args.nom, args.km, args.temps]):
            sys.exit("race add demande --date, --nom, --km et --temps.")
        con.execute(
            "INSERT INTO races (date, name, dist_km, time_s, is_race, notes) VALUES (?, ?, ?, ?, ?, ?)",
            (args.date, args.nom, args.km, metrics.parse_time(args.temps), 0 if args.test else 1, args.notes),
        )
        con.commit()
    for r in con.execute("SELECT * FROM races ORDER BY date"):
        kind = "course" if r["is_race"] else "test"
        v = metrics.vdot(r["dist_km"] * 1000, r["time_s"])
        print(f"#{r['id']} {r['date']} {r['name']} ({kind}) : {r['dist_km']} km en {metrics.fmt_time(r['time_s'])}, "
              f"VDOT {v:.1f}" + (f" — {r['notes']}" if r["notes"] else ""))


# --- Rapports sans LLM -----------------------------------------------------------

def cmd_report(args) -> None:
    con, prof, today = _ctx()
    print(f"Rapport au {today.isoformat()}\n")
    print(f"{'Semaine':<12}{'km':>7}{'sorties':>9}{'longue':>8}{'D+':>7}{'Z1-2':>7}{'Z3':>5}{'Z4+':>5}{'vélo h':>8}")
    for w in metrics.weekly_summary(con, args.weeks, today):
        pct = lambda v: f"{v}%" if v is not None else "-"
        print(f"{w['semaine']:<12}{w['km']:>7}{w['sorties']:>9}{w['longue_km']:>8}{w['dplus_m']:>7}"
              f"{pct(w['pct_z1_z2']):>7}{pct(w['pct_z3']):>5}{pct(w['pct_z4_plus']):>5}{w['velo_h']:>8}"
              + ("  (en cours)" if w["en_cours"] else ""))

    ls = metrics.load_status(con, today)
    print(f"\nCharge : CTL {ls['ctl_forme']} · ATL {ls['atl_fatigue']} · TSB {ls['tsb']} · "
          f"ratio 7j/28j {ls['ratio_7j_28j']}" + ("  ⚠ > 1,3" if (ls["ratio_7j_28j"] or 0) > 1.3 else ""))
    i28 = ls["intensite_28j"]
    if i28["pct_z1_z2"] is not None:
        print(f"Intensité 28 j : {i28['pct_z1_z2']} % Z1–Z2, {i28['pct_z3']} % Z3, {i28['pct_z4_plus']} % Z4+")

    refs = metrics.reference_performances(con, today)
    if refs:
        ref = refs[0]
        print(f"\nRéférence : {ref['nom']} du {ref['date']}, {ref['distance_km']} km en {ref['temps']} "
              f"(VDOT {ref['vdot']}, {ref['source']})")
        for g in profile_mod.goals(prof):
            if g.get("distance_km") and g.get("target"):
                pred = metrics.race_time_from_vdot(ref["vdot"], g["distance_km"] * 1000)
                gap = pred - metrics.parse_time(g["target"])
                print(f"  {g['name']} : prédiction {metrics.fmt_time(pred)} pour un objectif {g['target']} "
                      f"({'+' if gap > 0 else '-'}{metrics.fmt_time(abs(gap))})")

    eff = metrics.aerobic_efficiency(con, on=today)
    if eff:
        print("\nEfficacité aérobie (allure médiane, sorties route 5–16 km, FC moy. 140–148) :")
        print("  " + " · ".join(f"{e['mois']} {e['allure_mediane']} ({e['sorties']})" for e in eff[-6:]))

    print(f"\nDonnées 28 j : {ls['entrees_journal_28j']} entrées de journal, "
          f"{ls['courses_avec_rpe_28j']}/{ls['courses_28j']} courses avec RPE.")
    if ls["derniere_douleur"]:
        d = ls["derniere_douleur"]
        print(f"Dernière douleur : {d['zone']} {d['niveau']}/10 le {d['date']} (il y a {d['jours_depuis']} j).")


def cmd_card(args) -> None:
    con, prof, today = _ctx()
    print(athlete_card.build(con, prof, today))


def cmd_paces(args) -> None:
    con, prof, today = _ctx()
    _print_json(Toolbox(con, prof, today).get_paces(args.km, args.temps, args.vdot))


def cmd_predict(args) -> None:
    con, prof, today = _ctx()
    _print_json(Toolbox(con, prof, today).predict_race(args.km, args.temps, args.cible))


def cmd_check(args) -> None:
    con, prof, today = _ctx()
    plan = json.loads(Path(args.fichier).read_text(encoding="utf-8"))
    result = planning.check_plan(con, plan, prof, today)
    _print_json(result)
    sys.exit(0 if result["ok"] else 1)


# --- LLM -----------------------------------------------------------------------------

def _coach(args):
    from .llm import Coach
    con, prof, today = _ctx()
    return con, prof, today, Coach.create(con, prof, today, args.model)


def _show_plan(plan: dict) -> None:
    for s in plan.get("seances") or []:
        allure = f" @ {s['allure']}" if s.get("allure") else ""
        print(f"  {str(s.get('jour', '?')):<9} {str(s.get('type', '?')):<18} {s.get('distance_km', 0):>5} km{allure}")
        if s.get("contenu"):
            print(f"  {'':<9} {s['contenu']}")


def cmd_plan(args) -> None:
    from .llm import OllamaError
    con, prof, today, coach = _coach(args)
    monday = date.fromisoformat(args.semaine) if args.semaine else planning.next_monday(today)
    try:
        out = coach.propose_week(monday, args.note)
    except OllamaError as exc:
        sys.exit(str(exc))
    if args.verbose:
        print("Outils : " + "\n        ".join(coach.trace) + "\n")
    print(out["rationale"] + "\n")
    print(f"Semaine du {monday.isoformat()} :")
    _show_plan(out["plan"])
    check = out["check"]
    print(f"\ncheck_plan : {'OK' if check['ok'] else 'REFUSÉ'} après {out['attempts']} essai(s) — {check.get('resume')}")
    for v in check["violations"]:
        print(f"  - {v}")
    status = "propose"
    if check["ok"] and sys.stdin.isatty() and input("\nValider cette semaine ? [o/N] ").strip().lower() in ("o", "oui", "y"):
        status = "valide"
    cur = con.execute(
        "INSERT INTO plans (week_start, sessions, status, rationale) VALUES (?, ?, ?, ?)",
        (monday.isoformat(), json.dumps(out["plan"], ensure_ascii=False), status, out["rationale"]),
    )
    con.commit()
    print(f"Plan #{cur.lastrowid} enregistré ({status}).")


def cmd_plans(args) -> None:
    con = db.connect()
    if args.action == "list":
        for p in con.execute("SELECT id, week_start, status, created_at FROM plans ORDER BY id DESC LIMIT 20"):
            print(f"#{p['id']} semaine du {p['week_start']} — {p['status']} ({p['created_at']})")
        return
    if args.id is None:
        sys.exit("Indique l'id du plan.")
    row = con.execute("SELECT * FROM plans WHERE id = ?", (args.id,)).fetchone()
    if not row:
        sys.exit(f"Plan #{args.id} introuvable.")
    plan = json.loads(row["sessions"])
    if args.action == "show":
        print(f"Plan #{row['id']}, semaine du {row['week_start']} ({row['status']})\n")
        if row["rationale"]:
            print(row["rationale"] + "\n")
        _show_plan(plan)
    elif args.action in ("validate", "done", "drop"):
        status = {"validate": "valide", "done": "realise", "drop": "abandonne"}[args.action]
        con.execute("UPDATE plans SET status = ? WHERE id = ?", (status, args.id))
        con.commit()
        print(f"Plan #{args.id} : {status}.")
    elif args.action == "ics":
        out = Path(args.out or f"plan_{row['week_start']}.ics")
        out.write_text(planning.to_ics(plan, row["id"]), encoding="utf-8")
        print(f"Calendrier écrit : {out}")


def cmd_ask(args) -> None:
    from .llm import OllamaError
    _, _, _, coach = _coach(args)
    questions = [" ".join(args.question)] if args.question else None
    try:
        if questions:
            print(coach.ask(questions[0]))
            if args.verbose:
                print("\nOutils : " + ", ".join(coach.trace))
            return
        print("Coach prêt (Ctrl-D pour quitter).")
        while True:
            try:
                q = input("\n> ").strip()
            except EOFError:
                print()
                return
            if q:
                n = len(coach.trace)
                print(coach.ask(q))
                if args.verbose and len(coach.trace) > n:
                    print("\n[outils : " + ", ".join(coach.trace[n:]) + "]")
    except OllamaError as exc:
        sys.exit(str(exc))


def cmd_ui(args) -> None:
    from .web import serve
    serve(args.port, not args.no_browser, args.lan)


def cmd_eval(args) -> None:
    from .evaluate import run
    sys.exit(run(args.model, args.fichier))


# --- Parser --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="coach", description="Coach running local (intervals.icu + Ollama).")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("sync", help="importe les activités (CSV par défaut, ou API intervals.icu)")
    s.add_argument("--csv", help="chemin du CSV (défaut : COACH_CSV ou le plus récent *activities*.csv)")
    s.add_argument("--api", action="store_true", help="synchro via l'API intervals.icu (.env)")
    s.add_argument("--days", type=int, default=30, help="jours à récupérer via l'API (défaut 30)")
    s.set_defaults(func=cmd_sync)

    s = sub.add_parser("log", help="journal de la séance : RPE, sensations, douleur, sommeil")
    s.add_argument("texte", nargs="*", help="sensations en texte libre")
    s.add_argument("--rpe", type=int, choices=range(1, 11), metavar="1-10")
    s.add_argument("--douleur", help="« zone:niveau », ex. « mollet droit:2 »")
    s.add_argument("--sommeil", type=float, help="heures de sommeil")
    s.add_argument("--date", help="AAAA-MM-JJ (défaut : aujourd'hui)")
    s.set_defaults(func=cmd_log)

    s = sub.add_parser("race", help="courses et tests de référence")
    s.add_argument("action", choices=["add", "list"], nargs="?", default="list")
    s.add_argument("--date"), s.add_argument("--nom"), s.add_argument("--km", type=float)
    s.add_argument("--temps", help="h:mm:ss"), s.add_argument("--notes")
    s.add_argument("--test", action="store_true", help="test ou sortie de référence, pas une course")
    s.set_defaults(func=cmd_race)

    s = sub.add_parser("report", help="rapport sans LLM")
    s.add_argument("--weeks", type=int, default=6)
    s.set_defaults(func=cmd_report)

    s = sub.add_parser("card", help="affiche la fiche athlète envoyée au LLM")
    s.set_defaults(func=cmd_card)

    s = sub.add_parser("paces", help="VDOT et allures d'entraînement")
    s.add_argument("--km", type=float), s.add_argument("--temps"), s.add_argument("--vdot", type=float)
    s.set_defaults(func=cmd_paces)

    s = sub.add_parser("predict", help="prédiction de chrono")
    s.add_argument("--km", type=float, required=True), s.add_argument("--temps", required=True)
    s.add_argument("--cible", type=float, required=True, help="distance cible en km")
    s.set_defaults(func=cmd_predict)

    s = sub.add_parser("check", help="vérifie une semaine écrite à la main (fichier JSON)")
    s.add_argument("fichier")
    s.set_defaults(func=cmd_check)

    for name, func, helptext in (("plan", cmd_plan, "propose la semaine suivante (LLM + check_plan)"),
                                 ("ask", cmd_ask, "pose une question au coach (interactif sans argument)"),
                                 ("eval", cmd_eval, "questions de test : chiffres du LLM vs calculs")):
        s = sub.add_parser(name, help=helptext)
        s.add_argument("--model", help=f"modèle Ollama (défaut : {config.MODEL})")
        if name == "plan":
            s.add_argument("--semaine", help="lundi AAAA-MM-JJ (défaut : lundi prochain)")
            s.add_argument("--note", help="contexte, ex. « déplacement jeudi, pas de course »")
        if name == "ask":
            s.add_argument("question", nargs="*")
        if name == "eval":
            s.add_argument("--fichier", default=str(config.ROOT / "tests" / "eval_questions.yaml"))
        if name in ("plan", "ask"):
            s.add_argument("-v", "--verbose", action="store_true", help="affiche les appels d'outils")
        s.set_defaults(func=func)

    s = sub.add_parser("plans", help="plans enregistrés : list | show | validate | done | drop | ics")
    s.add_argument("action", choices=["list", "show", "validate", "done", "drop", "ics"], nargs="?", default="list")
    s.add_argument("id", type=int, nargs="?")
    s.add_argument("--out", help="fichier .ics (défaut : plan_<semaine>.ics)")
    s.set_defaults(func=cmd_plans)

    s = sub.add_parser("ui", help="interface web locale (http://127.0.0.1:8765)")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-browser", action="store_true", help="ne pas ouvrir le navigateur")
    s.add_argument("--lan", action="store_true", help="accessible depuis le réseau local (téléphone), avec jeton")
    s.set_defaults(func=cmd_ui)
    return p


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
