"""SQLite storage: connection handling, schema and first-run seeding.

All money is stored as integer cents to avoid floating point drift.
"""
from __future__ import annotations

import sqlite3
from typing import Dict

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts (
    id                    INTEGER PRIMARY KEY,
    name                  TEXT NOT NULL UNIQUE COLLATE NOCASE,
    kind                  TEXT NOT NULL DEFAULT 'everyday',
    opening_balance_cents INTEGER NOT NULL DEFAULT 0,
    created_at            TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS categories (
    id   INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    kind TEXT NOT NULL CHECK (kind IN ('expense', 'income', 'transfer'))
);

CREATE TABLE IF NOT EXISTS rules (
    id          INTEGER PRIMARY KEY,
    pattern     TEXT NOT NULL,
    match_type  TEXT NOT NULL DEFAULT 'contains'
                CHECK (match_type IN ('contains', 'starts_with', 'exact', 'regex')),
    field       TEXT NOT NULL DEFAULT 'description'
                CHECK (field IN ('description', 'merchant')),
    direction   TEXT NOT NULL DEFAULT 'any'
                CHECK (direction IN ('any', 'debit', 'credit')),
    category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
    priority    INTEGER NOT NULL DEFAULT 100,
    is_builtin  INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS imports (
    id             INTEGER PRIMARY KEY,
    account_id     INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    filename       TEXT NOT NULL DEFAULT '',
    imported_at    TEXT NOT NULL DEFAULT (datetime('now')),
    rows_total     INTEGER NOT NULL DEFAULT 0,
    rows_added     INTEGER NOT NULL DEFAULT 0,
    rows_duplicate INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS transactions (
    id              INTEGER PRIMARY KEY,
    account_id      INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    import_id       INTEGER REFERENCES imports(id) ON DELETE CASCADE,
    date            TEXT NOT NULL,              -- ISO yyyy-mm-dd
    seq             INTEGER NOT NULL DEFAULT 0, -- chronological order within an import
    description     TEXT NOT NULL,
    merchant        TEXT NOT NULL,
    merchant_key    TEXT NOT NULL,
    amount_cents    INTEGER NOT NULL,           -- + money in, - money out
    balance_cents   INTEGER,                    -- running balance from the bank, if provided
    category_id     INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    category_source TEXT CHECK (category_source IN ('manual', 'rule', 'learned')),
    rule_id         INTEGER REFERENCES rules(id) ON DELETE SET NULL,
    notes           TEXT NOT NULL DEFAULT '',
    fingerprint     TEXT NOT NULL,
    UNIQUE (account_id, fingerprint)
);
CREATE INDEX IF NOT EXISTS ix_txn_date ON transactions(date);
CREATE INDEX IF NOT EXISTS ix_txn_category ON transactions(category_id);
CREATE INDEX IF NOT EXISTS ix_txn_merchant ON transactions(merchant_key);

CREATE TABLE IF NOT EXISTS budget_plans (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE COLLATE NOCASE,
    is_active  INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS budget_lines (
    id           INTEGER PRIMARY KEY,
    plan_id      INTEGER NOT NULL REFERENCES budget_plans(id) ON DELETE CASCADE,
    category_id  INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
    amount_cents INTEGER NOT NULL,
    period       TEXT NOT NULL CHECK (period IN ('week', 'fortnight', 'month', 'quarter', 'year')),
    UNIQUE (plan_id, category_id)
);
"""

DEFAULT_SETTINGS: Dict[str, str] = {
    "currency_symbol": "$",
    "week_start": "0",          # 0 = Monday ... 6 = Sunday
    "month_start_day": "1",     # e.g. 15 if your "month" runs from payday to payday
    "year_start_month": "7",    # 7 = Australian financial year (July-June); 1 = calendar year
    "fortnight_anchor": "2024-01-01",
    "default_granularity": "month",
    "default_span": "6",
    # optional AI category suggestions on the Review page
    "llm_provider": "anthropic",     # anthropic | openai
    "llm_model": "claude-opus-5-5",  # Claude model
    "openai_model": "gpt-5-mini",
    "openai_base_url": "",           # blank = api.openai.com; or any OpenAI-compatible server
}


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    """Create tables and, on first run, seed default settings/categories/rules."""
    from . import seed

    conn.executescript(SCHEMA)
    for key, value in DEFAULT_SETTINGS.items():
        conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (key, value))
    already = conn.execute("SELECT value FROM settings WHERE key = 'seeded'").fetchone()
    if not already:
        seed.seed_defaults(conn)
        conn.execute("INSERT INTO settings(key, value) VALUES ('seeded', '1')")
    conn.commit()


def get_settings(conn: sqlite3.Connection) -> Dict[str, str]:
    values = dict(DEFAULT_SETTINGS)
    values.update({r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM settings")})
    return values


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


# --- Flask integration -------------------------------------------------------

def get_db() -> sqlite3.Connection:
    from flask import current_app, g

    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def close_db(_exc=None) -> None:
    from flask import g

    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_app(app) -> None:
    conn = connect(app.config["DATABASE"])
    try:
        init_schema(conn)
    finally:
        conn.close()
    app.teardown_appcontext(close_db)
