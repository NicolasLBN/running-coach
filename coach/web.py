"""Interface web locale : `coach ui` sert coach/static/index.html et une petite API JSON (bibliothèque standard)."""
from __future__ import annotations

import hmac
import json
import secrets
import socket
import threading
import uuid
import webbrowser
from datetime import date
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import config, db, ingest, metrics, planning, profile as profile_mod
from .tools import Toolbox, _distance_km

STATIC = Path(__file__).resolve().parent / "static"
_sessions: dict[str, "object"] = {}  # id → Coach (une conversation par onglet)
_sessions_lock = threading.Lock()
TOKEN: str | None = None  # défini en mode --lan : jeton exigé (cookie ou ?token=) sur chaque requête
TOKEN_PATH = config.ROOT / ".ui_token"


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _ctx():
    return db.connect(), profile_mod.load(), config.today()


# --- Lecture -------------------------------------------------------------------

def dashboard(_q: dict, _b: dict) -> dict:
    con, prof, today = _ctx()
    refs = metrics.reference_performances(con, today)
    goals = []
    for g in profile_mod.goals(prof):
        item = {"nom": g.get("name"), "date": g.get("date"), "objectif": g.get("target"),
                "distance_km": g.get("distance_km"), "priorite": g.get("priority")}
        if refs and g.get("distance_km") and g.get("target"):
            pred = metrics.race_time_from_vdot(refs[0]["vdot"], g["distance_km"] * 1000)
            gap = pred - metrics.parse_time(g["target"])
            item |= {"prediction": metrics.fmt_time(pred), "ecart_s": round(gap),
                     "ecart": ("+" if gap > 0 else "-") + metrics.fmt_time(abs(gap))}
        goals.append(item)
    return {
        "aujourdhui": today.isoformat(),
        "semaines": metrics.weekly_summary(con, 12, today),
        "charge": metrics.load_status(con, today),
        "references": refs[:3],
        "objectifs": goals,
        "efficacite": metrics.aerobic_efficiency(con, on=today)[-6:],
        "modele": config.MODEL,
    }


def paces(q: dict, _b: dict) -> dict:
    con, prof, today = _ctx()
    km = _distance_km(q["km"]) if q.get("km") else None
    vdot = float(q["vdot"]) if q.get("vdot") else None
    return Toolbox(con, prof, today).get_paces(km, q.get("temps") or None, vdot)


def predict(q: dict, _b: dict) -> dict:
    if not (q.get("km") and q.get("temps") and q.get("cible")):
        raise ApiError("Il faut une distance de référence, un temps et une distance cible.")
    con, prof, today = _ctx()
    return Toolbox(con, prof, today).predict_race(q["km"], q["temps"], q["cible"])


def journal_list(_q: dict, _b: dict) -> dict:
    con = db.connect()
    rows = con.execute("SELECT * FROM journal ORDER BY date DESC, id DESC LIMIT 30").fetchall()
    return {"entrees": [dict(r) for r in rows]}


def races_list(_q: dict, _b: dict) -> dict:
    con = db.connect()
    out = []
    for r in con.execute("SELECT * FROM races ORDER BY date DESC"):
        out.append({"id": r["id"], "date": r["date"], "nom": r["name"], "km": r["dist_km"],
                    "temps": metrics.fmt_time(r["time_s"]), "course": bool(r["is_race"]), "notes": r["notes"],
                    "vdot": round(metrics.vdot(r["dist_km"] * 1000, r["time_s"]), 1)})
    return {"courses": out}


def plans_list(_q: dict, _b: dict) -> dict:
    con = db.connect()
    rows = con.execute("SELECT * FROM plans ORDER BY id DESC LIMIT 20").fetchall()
    return {"plans": [{"id": r["id"], "semaine": r["week_start"], "statut": r["status"], "cree": r["created_at"],
                       "justification": r["rationale"], "plan": json.loads(r["sessions"])} for r in rows]}


# --- Écriture ------------------------------------------------------------------

def journal_add(_q: dict, b: dict) -> dict:
    rpe = int(b["rpe"]) if b.get("rpe") not in (None, "") else None
    if rpe is not None and not 1 <= rpe <= 10:
        raise ApiError("Le RPE va de 1 à 10.")
    level = int(b["douleur_niveau"]) if b.get("douleur_niveau") not in (None, "") else None
    zone = (b.get("douleur_zone") or "").strip() or None
    if (zone is None) != (level is None):
        raise ApiError("Pour une douleur, indique la zone et le niveau.")
    sleep = float(b["sommeil"]) if b.get("sommeil") not in (None, "") else None
    day = b.get("date") or config.today().isoformat()
    con = db.connect()
    con.execute(
        "INSERT INTO journal (date, rpe, feeling, pain_zone, pain_level, sleep_h) VALUES (?, ?, ?, ?, ?, ?)",
        (day, rpe, (b.get("texte") or "").strip() or None, zone, level, sleep),
    )
    con.commit()
    return {"ok": True}


def race_add(_q: dict, b: dict) -> dict:
    if not all(b.get(k) for k in ("date", "nom", "km", "temps")):
        raise ApiError("Date, nom, distance et temps sont obligatoires.")
    con = db.connect()
    con.execute(
        "INSERT INTO races (date, name, dist_km, time_s, is_race, notes) VALUES (?, ?, ?, ?, ?, ?)",
        (b["date"], b["nom"], _distance_km(b["km"]), metrics.parse_time(b["temps"]),
         0 if b.get("test") else 1, b.get("notes") or None),
    )
    con.commit()
    return {"ok": True}


def sync(_q: dict, _b: dict) -> dict:
    path = config.default_csv()
    if not path or not path.exists():
        raise ApiError("Aucun CSV *activities*.csv trouvé dans le dossier (ou COACH_CSV).")
    stats = ingest.ingest_csv(db.connect(), path)
    return {"source": path.name, **stats}


def plan_status(_q: dict, b: dict) -> dict:
    status = {"validate": "valide", "done": "realise", "drop": "abandonne"}.get(b.get("action"))
    if not status:
        raise ApiError("Action inconnue.")
    con = db.connect()
    con.execute("UPDATE plans SET status = ? WHERE id = ?", (status, int(b["id"])))
    con.commit()
    return {"ok": True, "statut": status}


# --- LLM -----------------------------------------------------------------------

def _coach(session: str | None):
    from .llm import Coach
    with _sessions_lock:
        if session and session in _sessions:
            return session, _sessions[session]
        _, prof, today = _ctx()
        con = db.connect(check_same_thread=False)
        session = uuid.uuid4().hex
        _sessions[session] = Coach.create(con, prof, today)
        return session, _sessions[session]


def ask(_q: dict, b: dict) -> dict:
    from .llm import OllamaError
    question = (b.get("question") or "").strip()
    if not question:
        raise ApiError("Question vide.")
    session, coach = _coach(b.get("session"))
    n = len(coach.trace)
    try:
        answer = coach.ask(question)
    except OllamaError as exc:
        raise ApiError(str(exc), 502) from exc
    return {"session": session, "reponse": answer, "outils": coach.trace[n:]}


def propose(_q: dict, b: dict) -> dict:
    from .llm import Coach, OllamaError
    con, prof, today = _ctx()
    monday = date.fromisoformat(b["semaine"]) if b.get("semaine") else planning.next_monday(today)
    coach = Coach.create(con, prof, today)
    try:
        out = coach.propose_week(monday, (b.get("note") or "").strip() or None)
    except OllamaError as exc:
        raise ApiError(str(exc), 502) from exc
    cur = con.execute(
        "INSERT INTO plans (week_start, sessions, status, rationale) VALUES (?, ?, ?, ?)",
        (monday.isoformat(), json.dumps(out["plan"], ensure_ascii=False), "propose", out["rationale"]),
    )
    con.commit()
    return {"id": cur.lastrowid, "check": out["check"], "essais": out["attempts"], "outils": coach.trace}


GET_ROUTES = {"/api/dashboard": dashboard, "/api/paces": paces, "/api/predict": predict,
              "/api/journal": journal_list, "/api/races": races_list, "/api/plans": plans_list}
POST_ROUTES = {"/api/journal": journal_add, "/api/races": race_add, "/api/sync": sync,
               "/api/plans/status": plan_status, "/api/ask": ask, "/api/plans/propose": propose}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # journal discret : seulement les erreurs
        if args and str(args[1]).startswith(("4", "5")):
            super().log_message(fmt, *args)

    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, obj) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _dispatch(self, routes: dict, body: dict) -> None:
        url = urlparse(self.path)
        func = routes.get(url.path)
        if func is None:
            return self._json(404, {"erreur": "route inconnue"})
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            self._json(200, func(query, body))
        except ApiError as exc:
            self._json(exc.status, {"erreur": str(exc)})
        except (ValueError, KeyError, TypeError) as exc:
            self._json(400, {"erreur": f"Entrée invalide : {exc}"})

    def _authorized(self) -> bool:
        """Mode --lan : le jeton arrive une fois par ?token= (puis cookie), sinon 401."""
        if TOKEN is None:
            return True
        url = urlparse(self.path)
        given = parse_qs(url.query).get("token", [""])[0]
        if given and hmac.compare_digest(given, TOKEN):
            self.send_response(303)
            self.send_header("Location", url.path or "/")
            self.send_header("Set-Cookie", f"coach_token={TOKEN}; Max-Age=31536000; Path=/; HttpOnly; SameSite=Strict")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == "coach_token" and hmac.compare_digest(value, TOKEN):
                return True
        self._send(401, "Accès refusé : ouvre le lien avec le jeton affiché dans le terminal du coach.".encode(),
                   "text/plain; charset=utf-8")
        return False

    def do_GET(self):
        if not self._authorized():
            return
        url = urlparse(self.path)
        if url.path in ("/", "/index.html"):
            return self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
        if url.path.startswith("/api/plans/") and url.path.endswith(".ics"):
            con = db.connect()
            row = con.execute("SELECT * FROM plans WHERE id = ?", (int(url.path.split("/")[-1][:-4]),)).fetchone()
            if not row:
                return self._json(404, {"erreur": "plan introuvable"})
            ics = planning.to_ics(json.loads(row["sessions"]), row["id"]).encode("utf-8")
            return self._send(200, ics, "text/calendar; charset=utf-8",
                              {"Content-Disposition": f'attachment; filename="plan_{row["week_start"]}.ics"'})
        self._dispatch(GET_ROUTES, {})

    def do_POST(self):
        if not self._authorized():
            return
        if self.headers.get("Origin") not in (None, f"http://{self.headers.get('Host')}"):
            return self._json(HTTPStatus.FORBIDDEN, {"erreur": "origine refusée"})
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return self._json(400, {"erreur": "JSON invalide"})
        self._dispatch(POST_ROUTES, body)


def _lan_ip() -> str:
    """Adresse locale utilisée pour sortir (aucun paquet envoyé)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.connect(("192.168.0.1", 9))
            return sock.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def _token() -> str:
    """Jeton persistant (COACH_UI_TOKEN ou .ui_token), pour ne pas re-scanner le lien à chaque lancement."""
    if config.UI_TOKEN:
        return config.UI_TOKEN
    if TOKEN_PATH.exists() and TOKEN_PATH.read_text().strip():
        return TOKEN_PATH.read_text().strip()
    token = secrets.token_urlsafe(16)
    TOKEN_PATH.write_text(token + "\n")
    TOKEN_PATH.chmod(0o600)
    return token


def serve(port: int = 8765, open_browser: bool = True, lan: bool = False) -> None:
    global TOKEN
    host = "0.0.0.0" if lan else "127.0.0.1"
    server = ThreadingHTTPServer((host, port), Handler)
    url = f"http://127.0.0.1:{port}"
    if lan:
        TOKEN = _token()
        url += f"/?token={TOKEN}"
        print(f"Coach sur le réseau local : http://{_lan_ip()}:{port}/?token={TOKEN}")
        print("Ouvre ce lien une fois sur le téléphone (même Wi-Fi) : le jeton est ensuite gardé en cookie.")
    else:
        print(f"Coach sur {url}")
    print("Ctrl-C pour arrêter.", flush=True)
    if open_browser:
        threading.Timer(0.5, webbrowser.open, (url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
