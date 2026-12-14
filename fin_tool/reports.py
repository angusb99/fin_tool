"""Aggregations behind the dashboard: totals, cash flow, category/merchant breakdowns, balances."""
from __future__ import annotations

import bisect
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Dict, List, Optional, Sequence

from .periods import Period

TXN_SELECT = """
SELECT t.id, t.account_id, t.date, t.description, t.merchant, t.merchant_key, t.amount_cents,
       t.balance_cents, t.category_id, t.category_source, t.notes,
       c.name AS category_name, c.kind AS category_kind, a.name AS account_name
FROM transactions t
LEFT JOIN categories c ON c.id = t.category_id
JOIN accounts a ON a.id = t.account_id
"""


def fetch_rows(conn: sqlite3.Connection, start: date, end: date, account_id: Optional[int] = None) -> List[sqlite3.Row]:
    sql = TXN_SELECT + " WHERE t.date >= ? AND t.date < ?"
    params: list = [start.isoformat(), end.isoformat()]
    if account_id:
        sql += " AND t.account_id = ?"
        params.append(account_id)
    return conn.execute(sql + " ORDER BY t.date, t.seq", params).fetchall()


def flow(row) -> str:
    """'income', 'expense' or 'transfer'. Uncategorised money is classed by its direction."""
    kind = row["category_kind"]
    if kind in ("income", "expense", "transfer"):
        return kind
    return "income" if row["amount_cents"] > 0 else "expense"


@dataclass
class Totals:
    income: int = 0      # cents, money in from income categories
    spending: int = 0    # cents, positive number = money spent (net of refunds in expense categories)
    transfers: int = 0   # cents, net movement through transfer categories
    count: int = 0

    @property
    def net(self) -> int:
        return self.income - self.spending

    @property
    def savings_rate(self) -> Optional[float]:
        return self.net / self.income if self.income > 0 else None


def totals(rows: Sequence) -> Totals:
    t = Totals()
    for r in rows:
        f = flow(r)
        t.count += 1
        if f == "income":
            t.income += r["amount_cents"]
        elif f == "expense":
            t.spending -= r["amount_cents"]
        else:
            t.transfers += r["amount_cents"]
    return t


def cashflow(rows: Sequence, periods: Sequence[Period]) -> List[Dict]:
    starts = [p.start.isoformat() for p in periods]
    buckets = [Totals() for _ in periods]
    for r in rows:
        i = bisect.bisect_right(starts, r["date"]) - 1
        if i < 0 or r["date"] >= periods[i].end.isoformat():
            continue
        t = buckets[i]
        f = flow(r)
        if f == "income":
            t.income += r["amount_cents"]
        elif f == "expense":
            t.spending -= r["amount_cents"]
    return [{"period": p, "income": t.income, "spending": t.spending, "net": t.net}
            for p, t in zip(periods, buckets)]


def by_category(rows: Sequence, kind: str = "expense") -> List[Dict]:
    agg: Dict = defaultdict(lambda: {"total": 0, "count": 0})
    for r in rows:
        if flow(r) != kind:
            continue
        key = r["category_id"]
        a = agg[key]
        a["category_id"] = key
        a["name"] = r["category_name"] or "Uncategorised"
        a["total"] += -r["amount_cents"] if kind == "expense" else r["amount_cents"]
        a["count"] += 1
    return sorted(agg.values(), key=lambda a: a["total"], reverse=True)


def top_merchants(rows: Sequence, limit: int = 8) -> List[Dict]:
    agg: Dict = defaultdict(lambda: {"total": 0, "count": 0, "categories": defaultdict(int)})
    for r in rows:
        if flow(r) != "expense":
            continue
        a = agg[r["merchant_key"]]
        a["merchant"] = r["merchant"]
        a["merchant_key"] = r["merchant_key"]
        a["total"] -= r["amount_cents"]
        a["count"] += 1
        a["categories"][r["category_name"] or "Uncategorised"] += 1
    out = sorted(agg.values(), key=lambda a: a["total"], reverse=True)[:limit]
    for a in out:
        a["category"] = max(a["categories"], key=a["categories"].get)
        del a["categories"]
    return out


# --- balances -----------------------------------------------------------------------

def daily_balances(conn: sqlite3.Connection, account_id: int) -> Dict[str, int]:
    """End-of-day balance (cents) for every day the account has transactions.

    Uses the bank's running balance where present, otherwise opening balance + cumulative amounts.
    """
    acct = conn.execute("SELECT opening_balance_cents FROM accounts WHERE id = ?", (account_id,)).fetchone()
    current = acct["opening_balance_cents"] if acct else 0
    out: Dict[str, int] = {}
    for r in conn.execute(
        "SELECT date, amount_cents, balance_cents FROM transactions WHERE account_id = ? "
        "ORDER BY date, import_id, seq", (account_id,)
    ):
        current = r["balance_cents"] if r["balance_cents"] is not None else current + r["amount_cents"]
        out[r["date"]] = current
    return out


def balance_on(daily: Dict[str, int], day: date) -> Optional[int]:
    """Latest known end-of-day balance on or before day."""
    keys = sorted(daily)
    i = bisect.bisect_right(keys, day.isoformat()) - 1
    return daily[keys[i]] if i >= 0 else None


def balance_series(conn: sqlite3.Connection, accounts: Sequence[sqlite3.Row], start: date, end: date,
                   max_points: int = 400) -> Dict:
    """Daily (or sampled) balances per account across [start, end) for the line chart."""
    dailies = {a["id"]: daily_balances(conn, a["id"]) for a in accounts}
    last_data = max((max(d) for d in dailies.values() if d), default=None)
    if last_data:
        end = min(end, date.fromisoformat(last_data) + timedelta(days=1))
    days = []
    d = start
    while d < end:
        days.append(d)
        d += timedelta(days=1)
    if len(days) > max_points:
        step = -(-len(days) // max_points)
        days = days[::step] + ([days[-1]] if (len(days) - 1) % step else [])
    series = []
    for a in accounts:
        daily = dailies[a["id"]]
        if not daily:
            continue
        keys = sorted(daily)
        first = keys[0]
        values = []
        for day in days:
            iso = day.isoformat()
            if iso < first:
                values.append(None)
                continue
            i = bisect.bisect_right(keys, iso) - 1
            values.append(daily[keys[i]] / 100)
        series.append({"id": a["id"], "name": a["name"], "values": values})
    return {"dates": [d.isoformat() for d in days], "series": series}
