"""Coach LLM : boucle d'appel d'outils sur l'API Ollama (/api/chat), sans dépendance externe."""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import date

from . import athlete_card, config, planning
from .tools import PLAN_JSON_SCHEMA, TOOL_SCHEMAS, Toolbox

MAX_TOOL_ROUNDS = 8
MAX_PLAN_FIXES = 3
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)


class OllamaError(RuntimeError):
    pass


def chat(messages: list[dict], tools: list[dict] | None = None, fmt: dict | str | None = None,
         model: str | None = None) -> dict:
    body: dict = {
        "model": model or config.MODEL,
        "messages": messages,
        "stream": False,
        "options": {"num_ctx": config.NUM_CTX, "temperature": 0.3},
    }
    if tools:
        body["tools"] = tools
    if fmt:
        body["format"] = fmt
    # qwen3 : réflexion coupée par défaut (sur GTX 1060, elle fait dépasser 10 min par question). COACH_THINK=1 la réactive.
    body["think"] = os.environ.get("COACH_THINK", "0") == "1"
    req = urllib.request.Request(
        f"{config.OLLAMA_URL}/api/chat", data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise OllamaError(f"Ollama a répondu {exc.code} : {exc.read().decode('utf-8', 'replace')}") from exc
    except TimeoutError as exc:  # levé pendant la lecture de la réponse, hors URLError
        raise OllamaError(
            f"Ollama n'a pas répondu en 600 s (modèle {model or config.MODEL}). Le modèle déborde "
            f"probablement de la VRAM : essaie COACH_THINK=0, un COACH_NUM_CTX plus petit ou un modèle plus léger."
        ) from exc
    except urllib.error.URLError as exc:
        raise OllamaError(
            f"Ollama injoignable sur {config.OLLAMA_URL} ({exc.reason}). Lance `ollama serve` "
            f"et vérifie que le modèle est installé (`ollama pull {model or config.MODEL}`)."
        ) from exc
    msg = data.get("message") or {}
    msg["content"] = _THINK_RE.sub("", msg.get("content") or "").strip()
    return msg


def system_prompt(card: str) -> str:
    return config.PROMPT_PATH.read_text(encoding="utf-8").replace("{fiche_athlete}", card)


@dataclass
class Coach:
    toolbox: Toolbox
    model: str | None = None
    messages: list[dict] = field(default_factory=list)
    trace: list[str] = field(default_factory=list)  # outils appelés, pour affichage

    @classmethod
    def create(cls, con, profile: dict, today: date, model: str | None = None) -> "Coach":
        card = athlete_card.build(con, profile, today)
        coach = cls(Toolbox(con, profile, today), model)
        coach.messages.append({"role": "system", "content": system_prompt(card)})
        return coach

    def _run_tools(self) -> str:
        for _ in range(MAX_TOOL_ROUNDS):
            msg = chat(self.messages, tools=TOOL_SCHEMAS, model=self.model)
            self.messages.append({k: v for k, v in msg.items() if k in ("role", "content", "tool_calls")})
            calls = msg.get("tool_calls") or []
            if not calls:
                return msg["content"]
            for call in calls:
                fn = call.get("function") or {}
                name, args = fn.get("name", ""), fn.get("arguments") or {}
                self.trace.append(f"{name}({json.dumps(args, ensure_ascii=False)})")
                self.messages.append({"role": "tool", "tool_name": name, "content": self.toolbox.call(name, args)})
        return "Je n'ai pas réussi à conclure, reformule la question."

    def ask(self, question: str) -> str:
        self.messages.append({"role": "user", "content": question})
        return self._run_tools()

    def propose_week(self, monday: date, note: str | None = None) -> dict:
        """Brouillon raisonné avec outils, puis JSON contraint, validé par check_plan (corrigé au besoin)."""
        request = (
            f"Prépare ma semaine d'entraînement du lundi {monday.isoformat()}."
            + (f" Contexte : {note}." if note else "")
            + " Consulte d'abord les outils utiles (get_load_status, get_weekly_summary, get_paces), "
              "puis explique en 5 phrases maximum la logique de la semaine. Pas encore de JSON."
        )
        rationale = self.ask(request)
        self.messages.append({"role": "user", "content": (
            f"Donne maintenant cette semaine en JSON (semaine = \"{monday.isoformat()}\"). "
            "Types possibles : " + ", ".join(sorted(planning.ALL_TYPES)) + ". "
            "Mets les jours de repos en type repos avec distance_km 0."
        )})
        result: dict = {}
        plan: dict = {}
        for attempt in range(1, MAX_PLAN_FIXES + 2):
            msg = chat(self.messages, fmt=PLAN_JSON_SCHEMA, model=self.model)
            self.messages.append({"role": "assistant", "content": msg["content"]})
            try:
                plan = json.loads(msg["content"])
                plan["semaine"] = monday.isoformat()
                result = self.toolbox.check_plan(plan)
            except (json.JSONDecodeError, TypeError, AttributeError) as exc:
                result = {"ok": False, "violations": [f"JSON invalide : {exc}"], "resume": {}}
            self.trace.append(f"check_plan (essai {attempt}) : {'OK' if result['ok'] else result['violations']}")
            if result["ok"]:
                break
            self.messages.append({"role": "user", "content": (
                "check_plan refuse cette semaine :\n- " + "\n- ".join(result["violations"])
                + "\nCorrige et renvoie la semaine complète en JSON."
            )})
        return {"plan": plan, "check": result, "rationale": rationale, "attempts": attempt}
