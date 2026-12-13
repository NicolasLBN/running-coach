"""Tests sans LLM : python3 -m unittest discover tests  (ou pytest)."""
from __future__ import annotations

import json
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from coach import athlete_card, db, ingest, llm, metrics, planning, profile as profile_mod  # noqa: E402
from coach.tools import Toolbox  # noqa: E402

CSV = ROOT / "i700361_activities.csv"
TODAY = date(2026, 12, 9)


def fresh_db():
    con = db.connect(":memory:")
    ingest.ingest_csv(con, CSV)
    return con


@unittest.skipUnless(CSV.exists(), "CSV d'activités absent")
class TestIngest(unittest.TestCase):
    def test_import_idempotent(self):
        con = db.connect(":memory:")
        first = ingest.ingest_csv(con, CSV)
        second = ingest.ingest_csv(con, CSV)
        self.assertEqual(first["ajoutees"], 309)
        self.assertEqual(second["ajoutees"], 0)
        self.assertEqual(second["total"], 309)

    def test_suspect_rides_flagged(self):
        con = fresh_db()
        names = [r["date"] for r in con.execute("SELECT date FROM activities WHERE suspect = 1 ORDER BY date")]
        self.assertEqual(names, ["2026-05-28", "2026-07-29", "2026-09-25", "2026-10-16"])


@unittest.skipUnless(CSV.exists(), "CSV d'activités absent")
class TestMetrics(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.con = fresh_db()

    def test_week_of_23_november(self):
        w = metrics.week_stats(self.con, date(2026, 11, 23))
        self.assertEqual(w["km"], 55.1)
        self.assertEqual(w["sorties"], 7)
        self.assertEqual(w["longue_km"], 18.0)

    def test_weekly_summary_order_and_current_week(self):
        weeks = metrics.weekly_summary(self.con, 4, TODAY)
        self.assertEqual([w["semaine"] for w in weeks], ["2026-11-16", "2026-11-23", "2026-11-30", "2026-12-07"])
        self.assertTrue(weeks[-1]["en_cours"])

    def test_load_status_matches_intervals(self):
        ls = metrics.load_status(self.con, TODAY)
        self.assertEqual(ls["ctl_forme"], 46.2)
        self.assertEqual(ls["atl_fatigue"], 51.6)
        self.assertEqual(ls["ratio_7j_28j"], 1.12)

    def test_reference_excludes_suspects(self):
        refs = metrics.reference_performances(self.con, TODAY)
        self.assertLess(refs[0]["vdot"], 60)


class TestFormulas(unittest.TestCase):
    def test_daniels_vdot_50(self):
        # Tables de Daniels, VDOT 50 : marathon 3:10:49, seuil 4:15/km, intervalles 3:55/km
        self.assertAlmostEqual(metrics.race_time_from_vdot(50, metrics.MARATHON_M), metrics.parse_time("3:10:49"), delta=60)
        p = metrics.training_paces(50)
        self.assertAlmostEqual(p["T_seuil"], 255, delta=3)
        self.assertAlmostEqual(p["I_intervalles"], 235, delta=3)

    def test_vdot_roundtrip(self):
        v = metrics.vdot(10000, 2400)
        self.assertAlmostEqual(metrics.race_time_from_vdot(v, 10000), 2400, delta=1)

    def test_riegel_half_to_marathon(self):
        self.assertEqual(metrics.fmt_time(metrics.riegel(5400, 21.0975, 42.195)), "3:07:39")

    def test_time_parsing(self):
        self.assertEqual(metrics.parse_time("1:29:59"), 5399)
        self.assertEqual(metrics.parse_time("42:10"), 2530)
        self.assertEqual(metrics.fmt_pace(255), "4:15/km")


def week(*sessions, semaine="2026-12-14", **extra):
    return {"semaine": semaine, "seances": [
        {"jour": j, "type": t, "distance_km": km, "contenu": "test"} for j, t, km in sessions
    ], **extra}


GOOD_WEEK = week(("mardi", "seuil", 12), ("mercredi", "endurance", 10), ("jeudi", "endurance", 8),
                 ("samedi", "endurance", 8), ("dimanche", "longue", 20))  # 58 km


@unittest.skipUnless(CSV.exists(), "CSV d'activités absent")
class TestCheckPlan(unittest.TestCase):
    def setUp(self):
        self.con = fresh_db()
        self.profile = {"availability": {}}

    def check(self, plan, profile=None):
        return planning.check_plan(self.con, plan, profile or self.profile, TODAY)

    def test_reasonable_week_passes(self):
        result = self.check(GOOD_WEEK)
        self.assertTrue(result["ok"], result["violations"])
        self.assertEqual(result["resume"]["km"], 58)

    def test_volume_jump_refused(self):
        plan = week(("mardi", "endurance", 15), ("mercredi", "endurance", 15), ("jeudi", "endurance", 15),
                    ("samedi", "endurance", 15), ("dimanche", "longue", 25))
        self.assertTrue(any("volume" in v for v in self.check(plan)["violations"]))

    def test_consecutive_hard_days_refused(self):
        plan = week(("mardi", "seuil", 12), ("mercredi", "vma", 10), ("vendredi", "endurance", 10),
                    ("dimanche", "longue", 18))
        self.assertTrue(any("d'affilée" in v for v in self.check(plan)["violations"]))

    def test_too_many_quality_sessions(self):
        plan = week(("lundi", "seuil", 10), ("mercredi", "vma", 10), ("vendredi", "tempo", 10),
                    ("dimanche", "endurance", 15))
        self.assertTrue(any("qualité" in v for v in self.check(plan)["violations"]))

    def test_long_run_share(self):
        plan = week(("mardi", "endurance", 8), ("jeudi", "endurance", 8), ("dimanche", "longue", 30))
        self.assertTrue(any("sortie la plus longue" in v for v in self.check(plan)["violations"]))

    def test_availability(self):
        prof = {"availability": {"days": ["mardi", "jeudi", "samedi", "dimanche"], "runs_per_week_max": 4}}
        violations = self.check(GOOD_WEEK, prof)["violations"]
        self.assertTrue(any("non disponible" in v for v in violations))
        self.assertTrue(any("sorties maximum" in v for v in violations))

    def test_pain_blocks_quality(self):
        self.con.execute("INSERT INTO journal (date, pain_zone, pain_level) VALUES ('2026-12-08', 'mollet', 5)")
        self.assertTrue(any("douleur" in v for v in self.check(GOOD_WEEK)["violations"]))

    def test_unknown_type_and_bad_day(self):
        violations = self.check(week(("funday", "sprint", 5)))["violations"]
        self.assertTrue(any("type inconnu" in v for v in violations))
        self.assertTrue(any("jour invalide" in v for v in violations))

    def test_ics_export(self):
        ics = planning.to_ics(GOOD_WEEK, 1)
        self.assertEqual(ics.count("BEGIN:VEVENT"), 5)
        self.assertIn("DTSTART;VALUE=DATE:20261215", ics)


@unittest.skipUnless(CSV.exists(), "CSV d'activités absent")
class TestCardAndTools(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.con = fresh_db()
        cls.profile = profile_mod.load(ROOT / "profile.yaml")

    def test_card_mentions_key_facts(self):
        card = athlete_card.build(self.con, self.profile, TODAY)
        self.assertIn("55.1 km", card)
        self.assertIn("NON RENSEIGNÉES", card)
        self.assertIn("Marathon de Milan", card)

    def test_tool_errors_are_returned_not_raised(self):
        tb = Toolbox(self.con, self.profile, TODAY)
        self.assertIn("erreur", json.loads(tb.call("nope", {})))
        self.assertIn("erreur", json.loads(tb.call("predict_race", {"ref_distance_km": 10})))


def fake_reply(content="", tool_calls=None):
    return {"role": "assistant", "content": content, "tool_calls": tool_calls or []}


@unittest.skipUnless(CSV.exists(), "CSV d'activités absent")
class TestLLMLoop(unittest.TestCase):
    """Boucle d'outils avec un faux Ollama."""

    def setUp(self):
        self.con = fresh_db()
        self.profile = profile_mod.load(ROOT / "profile.yaml")

    def test_ask_runs_tool_then_answers(self):
        replies = [
            fake_reply(tool_calls=[{"function": {"name": "get_load_status", "arguments": {}}}]),
            fake_reply("Ton ratio est de 1,12."),
        ]
        with mock.patch.object(llm, "chat", side_effect=replies) as chat:
            coach = llm.Coach.create(self.con, self.profile, TODAY)
            self.assertEqual(coach.ask("Mon ratio ?"), "Ton ratio est de 1,12.")
        tool_msg = next(m for m in coach.messages if m["role"] == "tool")
        self.assertEqual(tool_msg["tool_name"], "get_load_status")
        self.assertEqual(chat.call_count, 2)
        self.assertEqual(json.loads(tool_msg["content"])["ratio_7j_28j"], 1.12)

    def test_propose_week_fixes_violations(self):
        bad = week(("mardi", "seuil", 12), ("mercredi", "vma", 10), ("dimanche", "longue", 18))
        replies = [
            fake_reply("Semaine de seuil et sortie longue."),
            fake_reply(json.dumps(bad)),
            fake_reply(json.dumps(GOOD_WEEK)),
        ]
        with mock.patch.object(llm, "chat", side_effect=replies):
            coach = llm.Coach.create(self.con, self.profile, TODAY)
            out = coach.propose_week(date(2026, 12, 14))
        self.assertTrue(out["check"]["ok"])
        self.assertEqual(out["attempts"], 2)
        self.assertIn("check_plan refuse", coach.messages[-2]["content"])


if __name__ == "__main__":
    unittest.main()
