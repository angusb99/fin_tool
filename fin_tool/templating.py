"""Jinja filters and globals shared by every page."""
from __future__ import annotations

from datetime import date
from typing import Optional

from flask import g, request, url_for

from .db import get_db, get_settings
from .periods import GRAN_LABELS, GRAN_NOUN, SPANS


def current_settings() -> dict:
    if "settings" not in g:
        g.settings = get_settings(get_db())
    return g.settings


def money(cents: Optional[float], decimals: int = 2, signed: bool = False) -> str:
    if cents is None:
        return "—"
    symbol = current_settings().get("currency_symbol", "$")
    value = cents / 100
    body = f"{symbol}{abs(value):,.{decimals}f}"
    if round(value, decimals) < 0:
        return "−" + body
    if signed and round(value, decimals) > 0:
        return "+" + body
    return body


def money0(cents: Optional[float], signed: bool = False) -> str:
    return money(cents, 0, signed)


def compact_money(cents: Optional[float]) -> str:
    if cents is None:
        return "—"
    symbol = current_settings().get("currency_symbol", "$")
    v = abs(cents) / 100
    sign = "−" if cents < 0 else ""
    if v >= 1_000_000:
        return f"{sign}{symbol}{v / 1_000_000:.1f}M"
    if v >= 10_000:
        return f"{sign}{symbol}{v / 1000:.1f}K"
    return f"{sign}{symbol}{v:,.0f}"


def pct(value: Optional[float], decimals: int = 0) -> str:
    if value is None:
        return "—"
    return f"{value * 100:.{decimals}f}%"


def nice_date(iso) -> str:
    d = date.fromisoformat(iso) if isinstance(iso, str) else iso
    return f"{d.day} {d:%b %Y}"


def url_with(**changes) -> str:
    """Current URL with some query parameters changed (None removes them)."""
    args = request.args.to_dict()
    for k, v in changes.items():
        if v is None:
            args.pop(k, None)
        else:
            args[k] = v
    return url_for(request.endpoint, **(request.view_args or {}), **args)


def register(app) -> None:
    app.jinja_env.filters.update(
        money=money, money0=money0, compact_money=compact_money, pct=pct, nice_date=nice_date,
    )
    app.jinja_env.globals.update(
        url_with=url_with, GRAN_LABELS=GRAN_LABELS, GRAN_NOUN=GRAN_NOUN, SPANS=SPANS,
    )

    @app.context_processor
    def inject_nav():
        if request.endpoint in (None, "static"):
            return {}
        conn = get_db()
        n = conn.execute("SELECT COUNT(*) FROM transactions WHERE category_id IS NULL").fetchone()[0]
        return {"uncategorised_count": n, "settings": current_settings()}
