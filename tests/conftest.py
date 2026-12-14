from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from fin_tool import create_app
from fin_tool.db import connect, init_schema

FIXTURES = Path(__file__).parent / "fixtures"
TODAY = date(2026, 12, 14)


@pytest.fixture(autouse=True)
def _no_env_api_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)


@pytest.fixture
def app(tmp_path):
    return create_app({
        "TESTING": True,
        "SECRET_KEY": "test",
        "DATABASE": str(tmp_path / "test.db"),
        "UPLOAD_DIR": str(tmp_path / "uploads"),
        "LLM_KEY_DIR": str(tmp_path / "keys"),
        "TODAY": TODAY,
    })


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "unit.db"))
    init_schema(c)
    yield c
    c.close()


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def make_account(conn, name="Everyday") -> int:
    return conn.execute("INSERT INTO accounts(name) VALUES (?)", (name,)).lastrowid


def category_id(conn, name: str) -> int:
    return conn.execute("SELECT id FROM categories WHERE name = ?", (name,)).fetchone()[0]
