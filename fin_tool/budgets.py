"""Budget plans: per-category amounts on their own cadence, compared with actual spending
in whatever time scale you're viewing (amounts are pro-rated between cadences)."""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import date
from typing import Dict, List, Optional, Sequence

from .periods import PER_YEAR, Period, PeriodConfig, period_containing, shift
from .reports import fetch_rows, flow


def active_plan(conn: sqlite3.Connection) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM budget_plans ORDER BY is_active DESC, id LIMIT 1").fetchone()


def plan_lines(conn: sqlite3.Connection, plan_id: int) -> List[sqlite3.Row]:
    return conn.execute(
        "SELECT bl.*, c.name AS category_name, c.kind AS category_kind FROM budget_lines bl "
        "JOIN categories c ON c.id = bl.category_id WHERE bl.plan_id = ? "
        "ORDER BY c.kind DESC, c.name", (plan_id,)
    ).fetchall()


def prorate(amount_cents: int, cadence: str, period: Period) -> float:
    """Convert a budget on one cadence to the (possibly partial) period being viewed."""
    return amount_cents * PER_YEAR[cadence] / PER_YEAR[period.gran] * period.fraction


def actuals_by_category(rows: Sequence) -> Dict[Optional[int], int]:
    """category_id -> cents spent (expense) or received (income); positive numbers."""
    out: Dict[Optional[int], int] = defaultdict(int)
    for r in rows:
        f = flow(r)
        if f == "expense":
            out[r["category_id"]] -= r["amount_cents"]
        elif f == "income":
            out[r["category_id"]] += r["amount_cents"]
    return out


def _status(kind: str, budget: float, actual: int, pace: float, ongoing: bool) -> Dict[str, str]:
    if kind == "income":
        if budget and actual >= budget:
            return {"code": "good", "label": "Received", "icon": "✓"}
        if ongoing:
            return {"code": "neutral", "label": "Expected", "icon": "…"}
        return {"code": "warning", "label": "Below expected", "icon": "▼"}
    if actual > budget:
        return {"code": "critical", "label": "Over budget", "icon": "!"}
    if ongoing and budget and actual > pace * 1.1 and actual - pace > 100:
        return {"code": "warning", "label": "Ahead of pace", "icon": "▲"}
    return {"code": "good", "label": "On track" if ongoing else "Within budget", "icon": "✓"}


def status(conn: sqlite3.Connection, plan_id: int, period: Period, today: date,
           account_id: Optional[int] = None) -> Dict:
    rows = fetch_rows(conn, period.start, period.end, account_id)
    actual = actuals_by_category(rows)
    elapsed = period.elapsed_fraction(today)
    ongoing = 0 < elapsed < 1
    lines = []
    totals = {"expense": {"budget": 0.0, "actual": 0}, "income": {"budget": 0.0, "actual": 0}}
    budgeted_ids = set()
    for line in plan_lines(conn, plan_id):
        kind = line["category_kind"]
        if kind not in totals:
            continue
        budgeted_ids.add(line["category_id"])
        budget = prorate(line["amount_cents"], line["period"], period)
        spent = actual.get(line["category_id"], 0)
        pace = budget * elapsed
        lines.append({
            "category_id": line["category_id"],
            "name": line["category_name"],
            "kind": kind,
            "budget": round(budget),
            "actual": spent,
            "remaining": round(budget - spent),
            "pct": (spent / budget) if budget else (1.0 if spent else 0.0),
            "pace_pct": elapsed,
            "status": _status(kind, budget, spent, pace, ongoing),
        })
        totals[kind]["budget"] += budget
        totals[kind]["actual"] += spent
    unbudgeted = []
    names = {r["category_id"]: r["category_name"] or "Uncategorised" for r in rows}
    kinds = {r["category_id"]: flow(r) for r in rows}
    for cid, spent in sorted(actual.items(), key=lambda kv: -kv[1]):
        if cid not in budgeted_ids and kinds.get(cid) == "expense" and spent > 0:
            unbudgeted.append({"category_id": cid, "name": names.get(cid, "Uncategorised"), "actual": spent})
    exp = totals["expense"]
    exp_status = _status("expense", exp["budget"], exp["actual"], exp["budget"] * elapsed, ongoing)
    return {
        "period": period,
        "elapsed": elapsed,
        "ongoing": ongoing,
        "expense_lines": [l for l in lines if l["kind"] == "expense"],
        "income_lines": [l for l in lines if l["kind"] == "income"],
        "total_budget": round(exp["budget"]),
        "total_actual": exp["actual"],
        "total_pct": (exp["actual"] / exp["budget"]) if exp["budget"] else 0.0,
        "total_status": exp_status,
        "income_budget": round(totals["income"]["budget"]),
        "income_actual": totals["income"]["actual"],
        "unbudgeted": unbudgeted,
        "unbudgeted_total": sum(u["actual"] for u in unbudgeted),
    }


def history(conn: sqlite3.Connection, plan_id: int, gran: str, anchor: date, cfg: PeriodConfig,
            n: int = 6, account_id: Optional[int] = None) -> List[Dict]:
    """Budgeted vs actual spending for the last n periods (budgeted categories only)."""
    lines = [l for l in plan_lines(conn, plan_id) if l["category_kind"] == "expense"]
    ids = {l["category_id"] for l in lines}
    out = []
    for k in range(n - 1, -1, -1):
        p = period_containing(shift(anchor, gran, cfg, -k), gran, cfg)
        actual = actuals_by_category(fetch_rows(conn, p.start, p.end, account_id))
        out.append({
            "period": p,
            "budget": round(sum(prorate(l["amount_cents"], l["period"], p) for l in lines)),
            "actual": sum(v for cid, v in actual.items() if cid in ids),
        })
    return out


def suggest(conn: sqlite3.Connection, cfg: PeriodConfig, today: date, months: int = 3) -> Dict[int, int]:
    """Average monthly spend/income per category over the last `months` complete months."""
    current = period_containing(today, "month", cfg)
    first = period_containing(shift(current.start, "month", cfg, -months), "month", cfg)
    rows = fetch_rows(conn, first.start, current.start)
    if not rows:
        return {}
    # only average over months that actually have data, so a short history isn't diluted
    first_data = date.fromisoformat(rows[0]["date"])
    months_with_data = 0
    s = first.start
    while s < current.start:
        p = period_containing(s, "month", cfg)
        if p.end > first_data:
            months_with_data += 1
        s = p.end
    months_with_data = max(1, months_with_data)
    actual = actuals_by_category(rows)
    out = {}
    for cid, total in actual.items():
        if cid is None or total <= 0:
            continue
        out[cid] = int(round(total / months_with_data / 100.0)) * 100  # whole dollars
    return out
