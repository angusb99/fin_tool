from datetime import date

import pytest

from fin_tool import budgets, importer, reports
from fin_tool.periods import PeriodConfig, make_period, period_containing

from .conftest import TODAY, category_id, fixture_bytes, make_account

CAL = PeriodConfig()


@pytest.fixture
def loaded(conn):
    acct = make_account(conn)
    importer.import_file(conn, acct, fixture_bytes("bank_credit_debit.csv"))
    return conn, acct


def test_totals_exclude_transfers_and_count_uncategorised(loaded):
    conn, _ = loaded
    rows = reports.fetch_rows(conn, date(2026, 11, 1), date(2027, 1, 1))
    t = reports.totals(rows)
    assert t.income == 320000 * 2 + 1500           # two salaries + cashback
    # rent x2, coles, woolies, cafe x3, square-enix, myki, mystery shop (uncategorised); NOT the transfer
    assert t.spending == 280000 + 45000 + 9640 + 8420 + 650 + 550 * 2 + 2140 + 1000 + 4200
    assert t.transfers == -50000
    assert t.net == t.income - t.spending


def test_cashflow_buckets(loaded):
    conn, _ = loaded
    periods = [make_period(date(2026, 11, 1), "month", CAL), make_period(date(2026, 12, 1), "month", CAL)]
    rows = reports.fetch_rows(conn, date(2026, 11, 1), date(2027, 1, 1))
    flows = reports.cashflow(rows, periods)
    assert [f["income"] for f in flows] == [321500, 320000]
    assert flows[1]["spending"] == 45000 + 2140 + 1000 + 8420 + 650


def test_by_category_and_merchants(loaded):
    conn, _ = loaded
    rows = reports.fetch_rows(conn, date(2026, 11, 1), date(2027, 1, 1))
    cats = reports.by_category(rows)
    assert cats[0]["name"] == "Rent & Housing" and cats[0]["total"] == 325000
    assert any(c["name"] == "Uncategorised" and c["total"] == 4200 for c in cats)
    top = reports.top_merchants(rows, 3)
    assert top[0]["merchant"] == "Tom Smith Rent" and top[0]["count"] == 2


def test_daily_balances_use_bank_balance(loaded):
    conn, acct = loaded
    daily = reports.daily_balances(conn, acct)
    assert daily["2026-11-01"] == -280000
    assert daily["2026-11-28"] == 26560        # end of day after both cafe purchases
    assert daily["2026-12-14"] == 239350
    assert reports.balance_on(daily, date(2026, 12, 13)) == 248420
    assert reports.balance_on(daily, date(2026, 10, 1)) is None


def test_daily_balances_without_balance_column(conn):
    acct = conn.execute("INSERT INTO accounts(name, opening_balance_cents) VALUES ('Card', 10000)").lastrowid
    importer.import_file(conn, acct, fixture_bytes("positive_debits.csv"))
    daily = reports.daily_balances(conn, acct)
    assert daily == {"2026-09-01": 10000 - 123456, "2026-09-02": 10000 - 123456 + 3456}


def test_balance_series_samples_long_ranges(loaded):
    conn, acct = loaded
    accounts = conn.execute("SELECT * FROM accounts").fetchall()
    s = reports.balance_series(conn, accounts, date(2026, 10, 1), date(2027, 1, 1), max_points=30)
    assert len(s["dates"]) <= 31
    assert s["dates"][-1] == "2026-12-14"         # stops at the last day with data
    vals = s["series"][0]["values"]
    assert vals[0] is None and vals[-1] == pytest.approx(2393.50)


def test_prorate_between_cadences():
    month = make_period(date(2026, 12, 1), "month", CAL)
    week = make_period(date(2026, 12, 14), "week", CAL)
    assert budgets.prorate(120000, "month", month) == pytest.approx(120000)
    assert budgets.prorate(120000, "year", month) == pytest.approx(10000)
    assert budgets.prorate(52000, "month", week) == pytest.approx(52000 * 12 / (365.25 / 7))
    assert budgets.prorate(10000, "week", month) == pytest.approx(10000 * (365.25 / 7) / 12)


def _plan(conn, lines):
    plan = conn.execute("INSERT INTO budget_plans(name, is_active) VALUES ('P', 1)").lastrowid
    for cat, cents, cadence in lines:
        conn.execute("INSERT INTO budget_lines(plan_id, category_id, amount_cents, period) VALUES (?, ?, ?, ?)",
                     (plan, category_id(conn, cat), cents, cadence))
    return plan


def test_budget_status(loaded):
    conn, _ = loaded
    plan = _plan(conn, [("Rent & Housing", 40000, "month"), ("Groceries", 5000, "week"),
                        ("Dining & Takeaway", 10000, "month"), ("Salary", 320000, "month")])
    period = period_containing(TODAY, "month", CAL)    # December, 14 of 31 days gone
    s = budgets.status(conn, plan, period, TODAY)
    by_name = {l["name"]: l for l in s["expense_lines"]}
    assert by_name["Rent & Housing"]["status"]["code"] == "critical"     # 450 spent vs 400
    assert by_name["Groceries"]["budget"] == round(5000 * (365.25 / 7) / 12)
    assert by_name["Groceries"]["status"]["code"] == "good"
    assert by_name["Dining & Takeaway"]["actual"] == 650
    assert s["income_lines"][0]["status"]["code"] == "good"              # salary received
    assert s["ongoing"] and s["elapsed"] == pytest.approx(14 / 31)
    assert {u["name"] for u in s["unbudgeted"]} == {"Entertainment", "Transport"}


def test_budget_ahead_of_pace(loaded):
    conn, _ = loaded
    plan = _plan(conn, [("Groceries", 15000, "month")])
    s = budgets.status(conn, plan, period_containing(TODAY, "month", CAL), date(2026, 12, 14))
    line = s["expense_lines"][0]
    assert line["actual"] == 8420 and line["status"]["code"] == "warning"  # 56% spent, 45% through
    late = date(2026, 12, 28)                                                # 90% through: fine
    assert budgets.status(conn, plan, period_containing(late, "month", CAL), late)["expense_lines"][0][
        "status"]["code"] == "good"


def test_history_and_suggest(loaded):
    conn, _ = loaded
    plan = _plan(conn, [("Rent & Housing", 280000, "month")])
    hist = budgets.history(conn, plan, "month", TODAY, CAL, 3)
    assert [h["actual"] for h in hist] == [0, 280000, 45000]
    assert all(h["budget"] == 280000 for h in hist)
    suggestions = budgets.suggest(conn, CAL, TODAY)
    # only November has data among the last 3 complete months, so it isn't diluted
    assert suggestions[category_id(conn, "Rent & Housing")] == 280000
    assert suggestions[category_id(conn, "Groceries")] == 9600
