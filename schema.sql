-- Schéma de coach.db. Exécuté à chaque connexion (IF NOT EXISTS) : sans effet si les tables existent.

CREATE TABLE IF NOT EXISTS activities (
    id           TEXT PRIMARY KEY,      -- id intervals.icu
    start        TEXT NOT NULL,         -- date-heure locale ISO
    date         TEXT NOT NULL,         -- AAAA-MM-JJ
    type         TEXT NOT NULL,         -- Run, Ride, Walk, TrailRun…
    name         TEXT,
    dist_km      REAL,
    moving_s     INTEGER,
    elapsed_s    INTEGER,
    dplus_m      REAL,
    hr_avg       REAL,
    hr_max       REAL,
    cadence      REAL,
    load         REAL,                  -- icu_training_load
    ctl          REAL,                  -- icu_fitness (forme)
    atl          REAL,                  -- icu_fatigue (fatigue)
    rpe          REAL,
    race         INTEGER DEFAULT 0,
    z1_s INTEGER, z2_s INTEGER, z3_s INTEGER, z4_s INTEGER,
    z5_s INTEGER, z6_s INTEGER, z7_s INTEGER,
    pace_s_km    REAL,                  -- allure moyenne en mouvement
    dplus_per_km REAL,
    is_trail     INTEGER DEFAULT 0,     -- > 20 m D+/km : exclu des analyses d'allure
    suspect      INTEGER DEFAULT 0,     -- course plus rapide que 3:00/km : sans doute du vélo mal typé
    description  TEXT
);
CREATE INDEX IF NOT EXISTS idx_activities_date ON activities(date);

CREATE TABLE IF NOT EXISTS journal (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    date        TEXT NOT NULL,          -- jour de la séance
    rpe         INTEGER,                -- effort ressenti 1–10
    feeling     TEXT,                   -- sensations, texte libre
    pain_zone   TEXT,                   -- ex. « mollet droit »
    pain_level  INTEGER,                -- 0–10
    sleep_h     REAL,
    created_at  TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_journal_date ON journal(date);

CREATE TABLE IF NOT EXISTS races (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    date     TEXT NOT NULL,
    name     TEXT NOT NULL,
    dist_km  REAL NOT NULL,
    time_s   INTEGER NOT NULL,
    is_race  INTEGER NOT NULL DEFAULT 1,  -- 1 = vraie course, 0 = test ou sortie de référence
    notes    TEXT
);

CREATE TABLE IF NOT EXISTS plans (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    week_start  TEXT NOT NULL,          -- lundi de la semaine
    sessions    TEXT NOT NULL,          -- JSON
    status      TEXT NOT NULL DEFAULT 'propose',  -- propose | valide | realise | abandonne
    rationale   TEXT,                   -- explication du coach
    created_at  TEXT DEFAULT (datetime('now', 'localtime'))
);
