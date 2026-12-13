# Coach running local

Assistant d'entraînement 100 % local : les activités intervals.icu vont dans SQLite, le code calcule
les chiffres (volumes, charge, VDOT, prédictions), et un LLM servi par Ollama raisonne et rédige en
appelant ces calculs comme outils. Chaque semaine proposée passe par `check_plan`.

Objectifs : semi sous 1h30 fin janvier 2027, marathon de Milan en 3h10 en avril 2027.
Guide de conception : `Coach running IA locale guide technique.md`.

## Installation

Aucune dépendance hors bibliothèque standard, sauf PyYAML (déjà présent sur la plupart des Linux).

```bash
./coach.sh sync              # importe le CSV le plus récent du dossier dans coach.db
./coach.sh report            # rapport sans LLM
python3 -m unittest discover tests   # 23 tests
```

Pour le coach LLM, installer Ollama et un modèle 7–8B avec function calling (GTX 1060 6 Go) :

```bash
curl -fsSL https://ollama.com/install.sh | sh
ollama pull qwen3:8b
OLLAMA_CONTEXT_LENGTH=12288 ollama serve
./coach.sh eval              # 10 questions : chiffres du LLM vs calculs
```

Optionnel : `alias coach="$HOME/dev/running/coach.sh"` dans `~/.bashrc`.

## Commandes

| Commande | Rôle |
|---|---|
| `sync [--csv F] [--api --days 30]` | Import CSV (défaut) ou API intervals.icu, sans doublon |
| `log [texte] --rpe 6 --douleur "mollet droit:2" --sommeil 7` | Journal de la séance du jour (`--date` pour un autre jour) |
| `race add --date --nom --km --temps [--test]` / `race` | Courses et tests de référence (servent au VDOT) |
| `report [--weeks 6]` | Volumes, intensités, charge, prédictions vs objectifs, efficacité aérobie |
| `card` | Fiche athlète envoyée au LLM |
| `paces [--km --temps \| --vdot]` | VDOT et allures E/M/T/I/R |
| `predict --km --temps --cible` | Prédiction Riegel et VDOT |
| `check semaine.json` | Vérifie une semaine écrite à la main |
| `plan [--semaine AAAA-MM-JJ] [--note "..."] [-v]` | Le coach propose la semaine, validée par `check_plan` |
| `plans [list\|show\|validate\|done\|drop\|ics] [id]` | Plans enregistrés, export `.ics` |
| `ask ["question"] [-v]` | Question au coach, ou session interactive sans argument |
| `eval` | Questions de test (`tests/eval_questions.yaml`) |
| `ui [--lan] [--port 8765] [--no-browser]` | Interface web : tableau de bord, coach, prédictions et allures, journal, plans. `--lan` : accessible depuis le téléphone (même Wi-Fi), avec un jeton dans le lien |

## Routine hebdomadaire

1. Après chaque sortie : `coach log --rpe N "sensations"` (ou RPE et description dans intervals.icu).
2. Dimanche soir : nouvel export CSV (ou `sync --api`), `coach sync`, `coach report`.
3. `coach plan`, discussion avec `coach ask`, validation, puis `coach plans ics <id>`.

## Fonctionnement

```
CSV / API intervals.icu → coach/ingest.py → coach.db (SQLite)
                                               ↑
coach/metrics.py + coach/planning.py ──────────┘   calculs testés, sans IA
coach/tools.py      6 outils exposés au LLM (get_weekly_summary, get_activities,
                    get_load_status, get_paces, predict_race, check_plan)
coach/athlete_card.py  fiche athlète = profile.yaml + dernières semaines + charge + journal
coach/llm.py        boucle Ollama /api/chat : outils, puis JSON contraint pour les plans
coach/cli.py        commandes ci-dessus
```

- **Courses suspectes** : une « course » plus rapide que 3:00/km est marquée `suspect` et exclue des stats
  (4 cas dans l'export actuel, du vélo enregistré en course). `coach sync` les liste.
- **Trail** : plus de 20 m de D+ par km, exclu des analyses d'allure (VDOT, efficacité).
- **Référence de volume** de `check_plan` : moyenne des 3 dernières semaines complètes.
- **Règles** de `check_plan` réglables dans `profile.yaml` (`rules`).

## Configuration

Variables d'environnement ou `.env` (voir `.env.example`) : `COACH_MODEL`, `OLLAMA_URL`, `COACH_NUM_CTX`,
`COACH_THINK` (0 pour couper la réflexion de qwen3, plus rapide), `COACH_DB`, `COACH_PROFILE`, `COACH_CSV`,
`COACH_TODAY` (rejouer une date passée), `INTERVALS_ATHLETE_ID`, `INTERVALS_API_KEY`.

La synchro API n'a pas été testée contre le vrai service : vérifier les noms de champs avec la doc
intervals.icu au premier essai.

## À remplir dans `profile.yaml`

Dates des deux courses, jours disponibles, nombre de sorties max, jour de sortie longue, blessures passées.
Sans ces informations, le coach les demande et `check_plan` ne vérifie pas les disponibilités.
