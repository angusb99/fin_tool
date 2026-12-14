"""fin_tool - a local, private personal-finance planner.

Run with:  python -m fin_tool serve
"""
from __future__ import annotations

import os
import secrets
from datetime import date
from pathlib import Path
from typing import Optional

from flask import Flask, g


def _secret_key(instance: Path) -> str:
    path = instance / "secret_key"
    if not path.exists():
        path.write_text(secrets.token_hex(32))
        path.chmod(0o600)
    return path.read_text().strip()


def create_app(test_config: Optional[dict] = None) -> Flask:
    app = Flask(__name__, instance_relative_config=True)
    instance = Path(app.instance_path)
    instance.mkdir(parents=True, exist_ok=True)
    app.config.from_mapping(
        DATABASE=os.environ.get("FIN_TOOL_DB", str(instance / "finance.db")),
        UPLOAD_DIR=str(instance / "uploads"),
        LLM_KEY_DIR=str(instance),  # where optional AI API keys are saved (anthropic_api_key, openai_api_key)
        MAX_CONTENT_LENGTH=25 * 1024 * 1024,
        TODAY=None,  # tests can pin "today"
    )
    if test_config:
        app.config.update(test_config)
    if not app.config.get("SECRET_KEY"):
        app.config["SECRET_KEY"] = _secret_key(instance)
    Path(app.config["UPLOAD_DIR"]).mkdir(parents=True, exist_ok=True)

    from . import db, templating, web

    db.init_app(app)
    templating.register(app)
    app.register_blueprint(web.bp)
    return app


def today() -> date:
    from flask import current_app

    pinned = current_app.config.get("TODAY")
    return pinned if pinned else date.today()
