# Coach running IA locale : guide technique

Dec 9, 2026 · @Nicolas Lebon

## Objectifs et point de départ

L'assistant doit t'aider à passer de 1:37 sur 21,1 km (sortie du 6 décembre 2026) à moins de 1h30 au semi fin janvier 2027, puis à 3h10 au marathon de Milan en avril 2027.

| Objectif | Échéance | Allure cible | Référence actuelle dans le CSV |
| --- | --- | --- | --- |
| Semi sub 1h30 | Fin janvier 2027 (course à choisir) | 4:15 /km | 21,1 km en 1:37:07 à 4:36 /km, FC moy. 164 (6 déc. 2026) |
| Marathon 3h10 | Milan, avril 2027 (date à confirmer) | 4:30 /km | Rome, 22 mars 2026 : 43,1 km en 3:54 (temps en mouvement), 5:26 /km |

Les deux objectifs sont cohérents : avec la formule de Riegel, 1h30 au semi correspond à environ 3h08 au marathon. Le semi de janvier sert donc de test pour Milan. intervals.icu estime ton allure seuil à 4:25 /km (3,77 m/s), ta FC seuil à 177, ta FC max à 195 et ta FC de repos à 58.

### Ce que contient le CSV

Le fichier `i700361_activities.csv` est un export intervals.icu : 309 activités du 19 mars au 9 décembre 2026 (187 courses, 118 sorties vélo, 4 marches), 86 colonnes dont 56 renseignées.

- **Utilisable tel quel** : date, type, distance, temps en mouvement et total, D+, FC moyenne et max, cadence, charge (`icu_training_load`), forme et fatigue (`icu_fitness` = CTL, `icu_fatigue` = ATL), temps passé dans chaque zone FC (`hr_z1_secs` à `hr_z7_secs`), seuils (`threshold_pace`, `lthr`, `hr_max`).
- **Absent ou presque** : RPE renseigné sur 5 séances seulement, aucune description, aucune course marquée `race` (Rome ne l'est pas), pas de tours ni de splits. L'IA ne peut donc pas savoir ce qu'il y avait dans une séance de fractionné, ni comment tu l'as vécue.
- **Contexte récent** : été orienté trail (60 à 90 km/semaine avec beaucoup de D+, Contrevoz 77 km le 26 septembre), puis retour sur route en novembre à 55–62 km/semaine. Forme (CTL) 46, fatigue (ATL) 52 au 9 décembre.

&#91;embedded content: i700361\_activities.csv · courses uniquement, 16 mars au 9 décembre 2026\]

C'est la base de départ du coach : un volume stable mais encore loin des 80–100 km/semaine qu'on vise souvent pour un 3h10.

## Architecture cible

Le code calcule les chiffres, le LLM local raisonne et rédige : le modèle ne lit jamais le CSV brut, il appelle des fonctions qui interrogent une base SQLite.

&#91;embedded content: architecture du coach · 7 briques, tout en local\]

Cinq briques, toutes sur ta machine :

1. **Collecte** : export CSV intervals.icu aujourd'hui, puis l'API intervals.icu pour une synchro automatique (activités, et données de bien-être si tu en saisis).
2. **Base SQLite** `coach.db` : activités nettoyées, agrégats hebdomadaires, journal de séances (RPE, sensations, douleurs), plans proposés et validés.
3. **Moteur de calcul** en Python : volumes, charge, répartition des intensités, allures cibles, prédictions de chrono, contrôle de la progression de charge. Testé, sans IA.
4. **Profil athlète** `profile.yaml` : objectifs, dates, disponibilités, historique de blessures, préférences, macro-plan. C'est ce que l'IA « sait sur toi » en dehors des chiffres.
5. **Coach LLM** via Ollama : prompt système + fiche athlète compacte + outils (function calling). Il répond, propose une semaine, et chaque proposition passe par `check_plan` avant de t'être montrée.

Un RAG classique sur les 309 lignes serait une mauvaise idée : la recherche par similarité ne sait pas faire « kilomètres des 4 dernières semaines » ni « meilleure allure sur 10 km depuis octobre ». Un petit RAG reste utile plus tard pour des documents de méthode (tes notes sur Daniels ou Pfitzinger, par exemple), avec la brique de `RAG-llama`.

## Pipeline de données

Un script `ingest.py` charge le CSV (ou l'API) dans SQLite de façon idempotente, puis `metrics.py` recalcule les agrégats : relancer l'import ne crée jamais de doublon.

### Import et nettoyage

```python
# ingest.py
import sqlite3, pandas as pd

COLS = {
    "id": "id", "start_date_local": "start", "type": "type", "name": "name",
    "distance": "dist_m", "moving_time": "moving_s", "elapsed_time": "elapsed_s",
    "total_elevation_gain": "dplus_m", "average_heartrate": "hr_avg",
    "max_heartrate": "hr_max", "average_cadence": "cadence",
    "icu_training_load": "load", "icu_fitness": "ctl", "icu_fatigue": "atl",
    "icu_rpe": "rpe", "race": "race",
    **{f"hr_z{i}_secs": f"z{i}_s" for i in range(1, 8)},
}

def ingest(csv_path: str, db_path: str = "coach.db") -> None:
    df = pd.read_csv(csv_path, encoding="utf-8-sig", usecols=list(COLS))
    df = df.rename(columns=COLS)
    df["start"] = pd.to_datetime(df["start"])
    df["dist_km"] = df["dist_m"] / 1000
    df["pace_s_km"] = df["moving_s"] / df["dist_km"]
    df["dplus_per_km"] = df["dplus_m"] / df["dist_km"]
    # > 20 m de D+ par km : trail, exclu des analyses d'allure
    df["is_trail"] = df["dplus_per_km"] > 20
    with sqlite3.connect(db_path) as con:
        df.to_sql("activities_staging", con, if_exists="replace", index=False)
        con.execute("INSERT OR REPLACE INTO activities SELECT * FROM activities_staging")
```

Tables à créer une fois (`schema.sql`) :

- `activities` : une ligne par activité, clé `id`.
- `journal` : date, activité liée, RPE 1–10, sensations (texte libre), douleur (zone, 0–10), sommeil.
- `races` : tes courses et résultats, saisis à la main (le CSV ne les marque pas).
- `plans` : semaine, séances proposées (JSON), statut (proposé, validé, réalisé).

Pour la synchro automatique, l'API intervals.icu expose `GET /api/v1/athlete/{id}/activities?oldest=…&newest=…` en authentification basique (utilisateur `API_KEY`, mot de passe = ta clé API, à générer dans les réglages). La clé va dans un fichier `.env` hors git. Les champs renvoyés sont ceux du CSV ; vérifie la doc de l'API avant de coder.

### Métriques calculées

| Métrique | Calcul | Ce que le coach en fait |
| --- | --- | --- |
| Volume hebdo | Somme km, durée, D+ et nombre de sorties par semaine ISO, course seulement | Progression du volume vers le pic marathon |
| Sortie longue | Plus longue course de la semaine (km et durée) | Monter vers 30–35 km pour Milan |
| Répartition des intensités | Somme `z1_s` à `z7_s` sur 7 et 28 jours, en % | Vérifier qu'environ 80 % du temps reste en endurance |
| Charge aiguë / chronique | Charge sur 7 jours ÷ moyenne hebdo sur 28 jours | Alerte au-dessus de 1,3 |
| Forme / fatigue | `ctl`, `atl`, et TSB = CTL − ATL | Placer l'affûtage avant les courses |
| VDOT et allures | Formule de Daniels sur la meilleure perf récente (course ou test) | Allures E, M, T, I, R à jour |
| Prédiction | Riegel depuis une perf de référence | Dire si 1h30 et 3h10 sont à portée |
| Efficacité aérobie | Allure à FC fixe (par ex. 140–145) sur les sorties faciles plates | Mesurer le progrès sans test |

Les deux formules de référence, avec v la vitesse en m/min et t la durée en minutes :

```latex
\mathrm{VDOT} = \frac{-4{,}60 + 0{,}182258\,v + 0{,}000104\,v^2}{0{,}8 + 0{,}1894393\,e^{-0{,}012778\,t} + 0{,}2989558\,e^{-0{,}1932605\,t}}
```

```latex
T_2 = T_1 \times \left(\frac{D_2}{D_1}\right)^{1{,}06}
```

Chaque fonction de `metrics.py` a son test pytest sur une semaine que tu connais (par exemple, la semaine du 23 novembre 2026 doit donner 55,1 km en 7 sorties).

## Le modèle local

Sur ta machine (GTX 1060 6 Go, 30 Go de RAM, 12 cœurs), vise un modèle de 7–8 milliards de paramètres en Q4\_K\_M, servi par Ollama, avec un contexte de 8 000 à 16 000 tokens.

| Modèle (Ollama) | Taille Q4\_K\_M (approx.) | Function calling | Usage |
| --- | --- | --- | --- |
| `qwen3:8b` | \~5 Go | Oui | Premier choix : bon français, raisonnement, outils |
| `qwen2.5:7b` | \~4,7 Go | Oui | Repli si la VRAM sature avec un long contexte |
| `llama3.1:8b` | \~4,9 Go | Oui | Point de comparaison |
| `qwen2.5:3b` (celui de RAG-llama) | \~2 Go | Limité | Trop faible pour planifier, utile pour les tests de câblage |

Les tailles sont approximatives et la liste vieillit vite : prends le meilleur modèle 7–8B du moment qui supporte les outils dans Ollama. Un modèle de 12–14B tient en partie en RAM mais sera nettement plus lent ; mesure avant de choisir. Ollama expose aussi une API compatible OpenAI, donc ton code ne dépend pas du modèle. Si tu préfères rester sur la stack de `RAG-llama`, `llama-server` avec l'option `--jinja` gère aussi les outils.

```bash
curl -fsSL https://ollama.com/install.sh | sh
ollama pull qwen3:8b
OLLAMA_CONTEXT_LENGTH=12288 ollama serve
```

### Prompt système

```markdown
Tu es le coach de course à pied de Nicolas. Tu réponds en français, en tutoyant.

Règles :
- Tu ne calcules jamais toi-même un volume, une allure ou une charge : tu appelles un outil.
- Chaque chiffre que tu cites vient d'un outil ou de la fiche athlète, et tu dis lequel.
- Toute semaine proposée passe par check_plan avant d'être montrée.
- S'il manque une info (douleur, fatigue, disponibilités), tu la demandes au lieu de la supposer.
- En cas de douleur ou de maladie, tu proposes de réduire ou d'arrêter, et de consulter si ça persiste.
- Tu es honnête sur l'écart entre le niveau actuel et les objectifs.

{fiche_athlete}
```

### Fiche athlète injectée à chaque conversation (exemple)

Le code génère une fiche de 500 à 1 000 tokens à partir de `profile.yaml` et de la base, puis l'insère dans le prompt. Le détail reste accessible par les outils.

```markdown
## Profil (au 2026-12-09)
Objectifs : semi < 1:30 fin janvier 2027 ; marathon Milan 3:10, avril 2027.
Disponibilités : 6 sorties/semaine max, sortie longue le dimanche, fractionné mardi.
Seuils : allure seuil 4:25/km, FC seuil 177, FC max 195.
Phase actuelle : bloc spécifique semi (semaine 2 sur 7).

## 4 dernières semaines (course à pied)
sem. 16/11 : 57,8 km, 6 sorties, longue 19,2 km
sem. 23/11 : 55,1 km, 7 sorties, longue 18,0 km
...
Charge 7j/28j : 1,08. CTL 46, ATL 52, TSB -6.
Journal : aucune douleur signalée depuis 14 jours.
```

## Outils du coach (function calling)

Le LLM dispose de six fonctions Python ; c'est par elles qu'il « sait » des choses sur toi, et `check_plan` empêche qu'une semaine trop chargée te soit proposée.

| Outil | Entrées | Renvoie |
| --- | --- | --- |
| `get_weekly_summary` | `weeks` (nombre de semaines) | Volume, sorties, sortie longue, D+, % par zone FC, par semaine |
| `get_activities` | `start`, `end`, `type` | Liste d'activités (date, km, allure, FC, D+, RPE, notes du journal) |
| `get_load_status` | aucune | CTL, ATL, TSB, ratio 7j/28j, jours depuis la dernière douleur signalée |
| `get_paces` | `distance_km`, `time` ou `vdot` | VDOT et allures E, M, T, I, R (Daniels) |
| `predict_race` | `ref_distance_km`, `ref_time`, `target_distance_km` | Chrono prédit (Riegel) et allure |
| `check_plan` | Semaine proposée en JSON | Liste des règles violées, vide si OK |

Règles de `check_plan`, à ajuster avec ton expérience :

- volume de la semaine au plus 10 % au-dessus de la moyenne des 3 semaines précédentes, sauf semaine de reprise ;
- au plus 2 séances de qualité (seuil, VMA, allure spécifique) et jamais deux jours durs d'affilée ;
- sortie longue au plus 35 % du volume hebdomadaire ;
- ratio de charge 7j/28j projeté au plus 1,3 ;
- séances uniquement sur les jours disponibles de `profile.yaml` ;
- douleur ≥ 4/10 dans le journal des 7 derniers jours : aucune séance de qualité.

### Boucle d'appel

La librairie `ollama` construit le schéma des outils à partir des signatures et docstrings Python :

```python
# coach.py
from ollama import chat
import tools  # get_weekly_summary, get_activities, ..., check_plan

TOOLS = [tools.get_weekly_summary, tools.get_activities, tools.get_load_status,
         tools.get_paces, tools.predict_race, tools.check_plan]
BY_NAME = {f.__name__: f for f in TOOLS}

def ask(messages: list[dict], model: str = "qwen3:8b") -> str:
    for _ in range(8):  # garde-fou contre les boucles infinies
        resp = chat(model=model, messages=messages, tools=TOOLS)
        messages.append(resp.message)
        if not resp.message.tool_calls:
            return resp.message.content
        for call in resp.message.tool_calls:
            result = BY_NAME[call.function.name](**call.function.arguments)
            messages.append({"role": "tool", "tool_name": call.function.name,
                             "content": str(result)})
    return "Je n'ai pas réussi à conclure, reformule la question."
```

En mode « propose ma semaine », le code force la séquence : le modèle produit un JSON (jour, type, distance, allure, objectif), `check_plan` le valide, et en cas d'échec les violations lui sont renvoyées pour correction, au plus 3 fois. Le JSON validé est enregistré dans la table `plans`.

## Interface et routine hebdomadaire

Commence par une CLI (Typer) : c'est le plus rapide à construire et à déboguer. Une interface web viendra ensuite, soit Streamlit (quelques dizaines de lignes au-dessus de `coach.py`), soit Open WebUI branché sur Ollama avec tes outils déclarés.

```bash
coach sync                 # importe les nouvelles activités (CSV ou API)
coach log --rpe 6 "jambes lourdes, mollet droit 2/10"   # journal de la séance du jour
coach report               # rapport de la semaine, sans LLM
coach plan                 # propose la semaine suivante, validée par check_plan
coach ask "Je peux tenir 4:15 sur 15 km dimanche ?"
```

La routine qui fait progresser le coach, chaque semaine :

1. **Après chaque sortie** (30 s) : RPE et une phrase de sensations, dans intervals.icu (champ RPE et description) ou via `coach log`. C'est la donnée qui manque le plus aujourd'hui.
2. **Dimanche soir** : `coach sync`, puis `coach report` pour relire la semaine.
3. **Plan** : `coach plan`, tu discutes et ajustes, puis tu valides.
4. **Export** : la semaine validée part dans ton calendrier (fichier `.ics`) ou dans le calendrier intervals.icu via son API, pour la retrouver sur la montre.
5. **Bilan** : la semaine suivante, le code compare prévu et réalisé et l'ajoute à la fiche athlète.

## Plan de mise en œuvre

Cinq étapes, chacune utilisable seule ; vise les trois premières avant Noël pour que le coach accompagne tout le bloc semi.

1. **Données** (1 soirée) : `schema.sql`, `ingest.py`, import du CSV actuel. Terminé quand `coach.db` contient 309 activités et que relancer l'import n'en ajoute aucune.
2. **Calculs et rapport** (1–2 soirées) : `metrics.py`, tests pytest, `coach report` sans LLM. Terminé quand le rapport donne 55,1 km pour la semaine du 23 novembre et les mêmes CTL/ATL qu'intervals.icu.
3. **Profil et journal** (1 soirée) : `profile.yaml` rempli, `coach log`, table `races` avec Rome 2026 et le 21,1 km du 6 décembre.
4. **Coach LLM** (1 week-end) : Ollama, prompt système, fiche athlète, les six outils, `coach ask` et `coach plan`. Terminé quand 10 questions de test obtiennent des chiffres identiques à ceux du rapport.
5. **Automatisation** (plus tard) : synchro API intervals.icu, export du plan vers le calendrier, interface web.

### Arborescence

```text
running/
├── i700361_activities.csv   # export actuel
├── profile.yaml             # ce que le coach sait de toi
├── .env                     # clé API intervals.icu (hors git)
├── coach.db                 # SQLite (hors git)
├── schema.sql
├── coach/
│   ├── ingest.py            # CSV / API → SQLite
│   ├── metrics.py           # volumes, charge, VDOT, Riegel
│   ├── tools.py             # les 6 outils exposés au LLM
│   ├── athlete_card.py      # génère la fiche athlète
│   ├── llm.py               # boucle Ollama + outils
│   └── cli.py               # coach sync | log | report | plan | ask
├── prompts/system.md
└── tests/
    ├── test_metrics.py
    └── eval_questions.yaml  # questions de test et réponses attendues
```

Dépendances : `pandas`, `pyyaml`, `typer`, `ollama`, `pytest`, `python-dotenv`, `httpx` (API).

### `profile.yaml` de départ

```yaml
athlete:
  hr_max: 195
  lthr: 177
  resting_hr: 58
goals:
  - name: Semi-marathon
    date: 2027-01-XX          # course à choisir
    target: "1:29:59"
    priority: B
  - name: Marathon de Milan
    date: 2027-04-XX          # à confirmer
    target: "3:10:00"
    priority: A
availability:
  runs_per_week_max: null     # à remplir
  long_run_day: null
  max_weekday_minutes: null
history:
  injuries: []                # à remplir, même anciennes
  notes: "Été 2026 orienté trail (Contrevoz 77 km), retour route en novembre."
macro_plan:                   # à détailler avec le coach une fois les dates fixées
  - {phase: specifique_semi, until: semi}
  - {phase: recuperation, weeks: 1}
  - {phase: specifique_marathon, until: milan - 2 semaines}
  - {phase: affutage, weeks: 2}
```

## Limites et évolutions

Le coach sera aussi bon que ton journal : sans RPE ni sensations, il ne voit que des kilomètres et une FC moyenne.

- **Pas de fine-tuning** : 187 courses ne suffisent pas, et le CSV ne contient pas « la bonne décision » pour chaque situation. La personnalisation passe par la fiche athlète et le journal.
- **Un 8B se trompe** : il peut ignorer un outil ou mal lire un résultat. D'où `check_plan`, les questions de test et la règle « chaque chiffre cite sa source ».
- **Les formules sont des estimations** : Riegel et VDOT supposent un entraînement adapté à la distance ; le 21,1 km du 6 décembre n'était pas une course, donc la prédiction est prudente.
- **Santé** : le coach propose, tu décides. Une douleur qui dure passe par un médecin ou un physio, pas par le modèle.
- **Données** : tout reste local ; `coach.db`, `.env` et le CSV restent hors git.

Pistes pour plus tard :

- importer les tours et le stream FC/allure via l'API, pour que le coach voie le contenu réel des séances de fractionné ;
- ajouter HRV et sommeil (wellness intervals.icu) dans `get_load_status` ;
- un petit RAG sur tes notes de méthode, en réutilisant `RAG-llama` ;
- comparer chaque mois `qwen3:8b` à un modèle plus récent sur `eval_questions.yaml`.
