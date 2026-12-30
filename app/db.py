"""SQLite storage. One short-lived connection per transaction."""
import json
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from .labels import word_type

SCHEMA = """
CREATE TABLE IF NOT EXISTS words (
    id INTEGER PRIMARY KEY,
    term TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('saved', 'queued', 'active')),
    track TEXT NOT NULL DEFAULT 'recognise' CHECK (track IN ('recognise', 'use')),
    starred INTEGER NOT NULL DEFAULT 0,
    definition TEXT NOT NULL DEFAULT '',
    part_of_speech TEXT NOT NULL DEFAULT '',
    pronunciation TEXT NOT NULL DEFAULT '',
    key_ideas TEXT NOT NULL DEFAULT '[]',
    examples TEXT NOT NULL DEFAULT '[]',
    synonyms TEXT NOT NULL DEFAULT '[]',
    forms TEXT NOT NULL DEFAULT '[]',
    collocations TEXT NOT NULL DEFAULT '[]',
    situations TEXT NOT NULL DEFAULT '[]',
    themes TEXT NOT NULL DEFAULT '[]',
    purpose_ai TEXT NOT NULL DEFAULT '' CHECK (purpose_ai IN ('', 'waiting', 'done')),
    purpose_why TEXT NOT NULL DEFAULT '',
    hook TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '',
    ai_state TEXT NOT NULL DEFAULT '',
    ai_message TEXT NOT NULL DEFAULT '',
    spelling_ok INTEGER NOT NULL DEFAULT 0,
    created_day TEXT NOT NULL,
    introduced_day TEXT,
    sentence_due TEXT,
    internalised_day TEXT
);
CREATE INDEX IF NOT EXISTS words_term ON words (term COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS cards (
    id INTEGER PRIMARY KEY,
    word_id INTEGER NOT NULL REFERENCES words (id) ON DELETE CASCADE,
    direction TEXT NOT NULL CHECK (direction IN ('meaning', 'produce')),
    phase TEXT NOT NULL CHECK (phase IN ('learn', 'review', 'relearn')),
    due TEXT NOT NULL,
    next_step INTEGER NOT NULL DEFAULT 0,
    hits INTEGER NOT NULL DEFAULT 0,
    successes INTEGER NOT NULL DEFAULT 0,
    misses INTEGER NOT NULL DEFAULT 0,
    long_streak INTEGER NOT NULL DEFAULT 0,
    last_day TEXT,
    last_tick INTEGER NOT NULL DEFAULT 0,
    seen INTEGER NOT NULL DEFAULT 0,
    UNIQUE (word_id, direction)
);
CREATE INDEX IF NOT EXISTS cards_due ON cards (due);

CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY,
    card_id INTEGER NOT NULL REFERENCES cards (id) ON DELETE CASCADE,
    word_id INTEGER NOT NULL REFERENCES words (id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    at TEXT NOT NULL,
    direction TEXT NOT NULL,
    phase TEXT NOT NULL,
    correct INTEGER NOT NULL,
    typed TEXT NOT NULL DEFAULT '',
    response_ms INTEGER,
    elapsed_days INTEGER,
    before TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reviews_day ON reviews (day);
CREATE INDEX IF NOT EXISTS reviews_word ON reviews (word_id, day);

CREATE TABLE IF NOT EXISTS sentences (
    id INTEGER PRIMARY KEY,
    word_id INTEGER NOT NULL REFERENCES words (id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    situation TEXT NOT NULL,
    text TEXT NOT NULL,
    passed INTEGER,
    judge TEXT NOT NULL DEFAULT '',
    feedback TEXT NOT NULL DEFAULT '{}',
    rewrite TEXT NOT NULL DEFAULT '',
    rewrite_feedback TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS sentences_word ON sentences (word_id);

CREATE TABLE IF NOT EXISTS writings (
    id INTEGER PRIMARY KEY,
    day TEXT NOT NULL,
    prompt TEXT NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    feedback TEXT NOT NULL DEFAULT '{}',
    state TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'checking', 'done'))
);

CREATE TABLE IF NOT EXISTS uses (
    id INTEGER PRIMARY KEY,
    word_id INTEGER NOT NULL REFERENCES words (id) ON DELETE CASCADE,
    writing_id INTEGER REFERENCES writings (id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    text TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

DEFAULTS = {
    "recognise_gaps": [1, 3, 7, 12, 18, 30, 60, 60, 60, 120, 180, 365],
    "use_gaps": [1, 2, 4, 7, 12, 18, 30],
    "internalised_gap": 60,
    "new_recognise": 10,
    "new_use": 1,
    "max_reviews": 200,
    "max_sentences": 4,
    "reminder_time": "19:00",
}

JSON_FIELDS = ("key_ideas", "examples", "synonyms", "forms", "collocations", "situations", "themes")


class Store:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)
            self._upgrade(conn)
            conn.execute("INSERT OR IGNORE INTO settings VALUES ('secret', ?)", (json.dumps(secrets.token_hex(32)),))
            # A check interrupted by a restart must not stay open for ever. (Pending words are simply picked up again.)
            conn.execute("UPDATE writings SET state = 'open' WHERE state = 'checking'")
        finally:
            conn.close()

    @staticmethod
    def _upgrade(conn):
        """Bring a database from an earlier version up to date. All or nothing, and harmless to repeat."""
        conn.execute("BEGIN IMMEDIATE")
        try:
            columns = {r["name"] for r in conn.execute("PRAGMA table_info(words)")}
            for name in {"purpose_ai", "purpose_why"} - columns:
                conn.execute(f"ALTER TABLE words ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
            if "themes" not in columns:
                conn.execute("ALTER TABLE words ADD COLUMN themes TEXT NOT NULL DEFAULT '[]'")
                for row in conn.execute("SELECT id, part_of_speech FROM words WHERE part_of_speech <> ''").fetchall():
                    if known := word_type(row["part_of_speech"]):  # it used to be free text
                        conn.execute("UPDATE words SET part_of_speech = ? WHERE id = ?", (known, row["id"]))
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @contextmanager
    def tx(self):
        """A write transaction: commits on success, rolls back on any error."""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
        finally:
            conn.close()

    def backup(self, day: date, keep: int = 14) -> Path:
        folder = self.path.parent / "backups"
        folder.mkdir(exist_ok=True)
        target = folder / f"vocab-{day.isoformat()}.db"
        partial = target.with_suffix(".partial")
        partial.unlink(missing_ok=True)
        source, dest = self._connect(), sqlite3.connect(partial)
        try:
            source.backup(dest)
        finally:
            source.close()
            dest.close()
        partial.replace(target)
        for old in sorted(folder.glob("vocab-*.db"))[:-keep]:
            old.unlink()
        return target


def get_setting(db, key):
    row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return json.loads(row["value"]) if row else DEFAULTS.get(key)


def set_setting(db, key, value):
    db.execute("INSERT INTO settings VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, json.dumps(value)))


def word_dict(row) -> dict:
    word = dict(row)
    for name in JSON_FIELDS:
        word[name] = json.loads(word[name])
    return word
