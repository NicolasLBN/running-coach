"""Évaluation du LLM : ses chiffres doivent être ceux des calculs (tests/eval_questions.yaml)."""
from __future__ import annotations

import time
from datetime import date
from pathlib import Path

import yaml

from . import db, profile as profile_mod
from .llm import Coach, OllamaError


def _normalise(text: str) -> str:
    return text.replace(",", ".").replace(" ", " ").lower()


def run(model: str | None, path: str) -> int:
    spec = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    today = date.fromisoformat(str(spec["today"]))
    con, prof = db.connect(), profile_mod.load()
    passed = 0
    for i, q in enumerate(spec["questions"], start=1):
        coach = Coach.create(con, prof, today, model)  # conversation neuve à chaque question
        start = time.monotonic()
        try:
            answer = coach.ask(q["question"])
        except OllamaError as exc:
            print(exc)
            return 2
        ok = any(_normalise(str(a)) in _normalise(answer) for a in q["attendu"])
        passed += ok
        print(f"[{'OK ' if ok else 'KO '}] {i:>2}. {q['question']}  ({time.monotonic() - start:.0f} s)")
        print(f"        outils : {', '.join(coach.trace) or 'aucun'}")
        if not ok:
            print(f"        attendu : {q['attendu']}\n        réponse : {answer[:400]}")
    total = len(spec["questions"])
    print(f"\n{passed}/{total} réponses avec les bons chiffres.")
    return 0 if passed == total else 1
