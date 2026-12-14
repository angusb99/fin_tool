"""End-to-end tests through the Flask test client."""
import io
import re

import pytest

from fin_tool.db import connect

from .conftest import fixture_bytes


def _db(app):
    return connect(app.config["DATABASE"])


def _upload(client, name="bank_credit_debit.csv", **form):
    data = {"file": (io.BytesIO(fixture_bytes(name)), name), "account_id": "new",
            "new_account_name": "Everyday", "new_account_kind": "everyday"}
    data.update(form)
    return client.post("/import/preview", data=data, content_type="multipart/form-data")


def _commit(client, preview_html, account_id="new", name="Everyday"):
    token = re.search(r'name="token" value="([0-9a-f]{32})"', preview_html).group(1)
    return client.post("/import/commit", data={
        "token": token, "filename": "x.csv", "remap": "1", "has_header": "1",
        "col_date": "0", "col_description": "1", "col_amount": "-1", "col_credit": "2", "col_debit": "3",
        "col_balance": "4", "date_format": "%d/%m/%Y", "account_id": account_id, "new_account_name": name,
    })


@pytest.fixture
def loaded(client):
    r = _upload(client)
    assert r.status_code == 200
    r = _commit(client, r.get_data(as_text=True))
    assert r.status_code == 302
    return client


def test_welcome_before_any_data(client):
    r = client.get("/")
    assert r.status_code == 200 and b"Import your first CSV" in r.data


def test_import_preview_detects_and_summarises(client):
    r = _upload(client)
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert "Transactions read</dt><dd><strong>14</strong>" in html
    assert "Newest first" in html
    assert "Import 14 transactions" in html
    assert "Groceries" in html  # category preview


def test_import_commit_then_duplicate_preview(client, app):
    r = _commit(client, _upload(client).get_data(as_text=True))
    assert r.status_code == 302 and r.headers["Location"].endswith("/review")
    with _db(app) as conn:
        assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 14
        acct = conn.execute("SELECT id FROM accounts").fetchone()[0]
    html = _upload(client, account_id=str(acct)).get_data(as_text=True)
    assert "Already imported</dt><dd>14" in html
    assert "Import 0 transactions" in html


def test_import_rejects_bad_token(client):
    assert client.post("/import/commit", data={"token": "../../etc/passwd"}).status_code == 400


@pytest.mark.parametrize("path", [
    "/", "/?gran=week&span=12", "/?gran=fortnight&span=all", "/?gran=quarter&span=3", "/?gran=year&span=1",
    "/?span=custom&from=2026-11-05&to=2026-12-10", "/?at=2026-06-01", "/?account=1",
    "/transactions", "/transactions?category=none", "/transactions?kind=expense&sort=amount_asc&q=cafe",
    "/transactions?source=auto&page=2", "/review", "/import", "/accounts", "/categories", "/budgets",
    "/settings", "/export.csv",
])
def test_pages_render(loaded, path):
    r = loaded.get(path)
    assert r.status_code == 200, path


def test_dashboard_numbers(loaded):
    html = loaded.get("/?gran=month&span=3").get_data(as_text=True)
    assert "$2,393.50" in html                    # latest balance (hero)
    assert "Income vs spending" in html and 'id="cash-data"' in html
    assert "need a category" in html              # MYSTERY SHOP is uncategorised
    assert 'aria-label="Earlier"' in html and 'aria-label="Later"' in html
    earlier = loaded.get("/?gran=month&span=3&at=2026-09-01").get_data(as_text=True)
    assert "1 Jul – 30 Sep 2026" in earlier


def test_set_category_api_learns_and_offers_rule(loaded, app):
    with _db(app) as conn:
        tid = conn.execute("SELECT id FROM transactions WHERE merchant = 'CORNER CAFE' ORDER BY id").fetchone()[0]
        bars = conn.execute("SELECT id FROM categories WHERE name = 'Bars & Pubs'").fetchone()[0]
    r = loaded.post(f"/api/transactions/{tid}", json={"category_id": bars})
    data = r.get_json()
    assert data["ok"] and data["propagated"] == 2 and data["source"] == "manual"
    assert data["rule_exists"] is False and len(data["merchant_rows"]) == 3
    r = loaded.post("/api/rules", json={"pattern": "CORNER CAFE", "match_type": "contains", "field": "description",
                                        "direction": "any", "category_id": str(bars), "priority": "100"})
    assert r.get_json()["ok"]
    assert loaded.post(f"/api/transactions/{tid}", json={"category_id": bars}).get_json()["rule_exists"] is True


def test_set_category_rejects_unknown(loaded, app):
    with _db(app) as conn:
        tid = conn.execute("SELECT id FROM transactions LIMIT 1").fetchone()[0]
    assert loaded.post(f"/api/transactions/{tid}", json={"category_id": 99999}).status_code == 400
    assert loaded.post("/api/transactions/99999", json={"category_id": None}).status_code == 404


def test_bulk_update(loaded, app):
    with _db(app) as conn:
        ids = [r[0] for r in conn.execute("SELECT id FROM transactions LIMIT 3")]
        other = conn.execute("SELECT id FROM categories WHERE name = 'Other'").fetchone()[0]
    r = loaded.post("/api/transactions/bulk", json={"ids": ids, "category_id": other})
    assert r.get_json()["updated"] == 3
    with _db(app) as conn:
        assert conn.execute("SELECT COUNT(*) FROM transactions WHERE category_id = ? AND category_source = 'manual'",
                            (other,)).fetchone()[0] == 3


def test_review_flow_with_rule(loaded, app):
    html = loaded.get("/review").get_data(as_text=True)
    assert "MYSTERY SHOP" in html
    with _db(app) as conn:
        shopping = conn.execute("SELECT id FROM categories WHERE name = 'Shopping'").fetchone()[0]
    r = loaded.post("/api/review", json={"merchant_key": "MYSTERY SHOP", "category_id": str(shopping),
                                         "create_rule": True, "pattern": "mystery shop"})
    data = r.get_json()
    assert data["ok"] and data["updated"] == 1 and data["rule_id"] and data["remaining"] == 0
    assert b"All caught up" in loaded.get("/review").data
    assert loaded.post("/api/review", json={"merchant_key": "X"}).status_code == 400


def test_rule_tester_and_crud(loaded, app):
    data = loaded.get("/api/rules/test?pattern=cafe&match_type=contains&field=merchant&direction=any").get_json()
    assert data["ok"] and data["count"] == 3
    assert loaded.get("/api/rules/test?pattern=(&match_type=regex").get_json()["ok"] is False
    with _db(app) as conn:
        other = conn.execute("SELECT id FROM categories WHERE name = 'Other'").fetchone()[0]
    r = loaded.post("/rules", data={"pattern": "corner", "match_type": "contains", "field": "merchant",
                                    "direction": "debit", "category_id": str(other), "priority": "100"})
    assert r.status_code == 302
    with _db(app) as conn:
        rule_id = conn.execute("SELECT id FROM rules WHERE pattern = 'corner'").fetchone()[0]
        assert conn.execute("SELECT COUNT(*) FROM transactions WHERE rule_id = ?", (rule_id,)).fetchone()[0] == 3
    assert loaded.post(f"/rules/{rule_id}/delete").status_code == 302
    with _db(app) as conn:
        assert conn.execute("SELECT COUNT(*) FROM transactions WHERE merchant = 'CORNER CAFE' AND category_id = ?",
                            (other,)).fetchone()[0] == 0
    # invalid regex is refused
    loaded.post("/rules", data={"pattern": "(", "match_type": "regex", "category_id": str(other)})
    with _db(app) as conn:
        assert not conn.execute("SELECT 1 FROM rules WHERE pattern = '('").fetchone()


def test_category_delete_moves_transactions(loaded, app):
    with _db(app) as conn:
        dining = conn.execute("SELECT id FROM categories WHERE name = 'Dining & Takeaway'").fetchone()[0]
        bars = conn.execute("SELECT id FROM categories WHERE name = 'Bars & Pubs'").fetchone()[0]
    loaded.post(f"/categories/{dining}/delete", data={"move_to": str(bars)})
    with _db(app) as conn:
        assert not conn.execute("SELECT 1 FROM categories WHERE id = ?", (dining,)).fetchone()
        assert conn.execute("SELECT COUNT(*) FROM transactions WHERE merchant = 'CORNER CAFE' AND category_id = ?",
                            (bars,)).fetchone()[0] == 3


def test_budget_lifecycle(loaded, app):
    r = loaded.post("/budgets/plans", data={"name": "Main"})
    assert r.status_code == 302 and "suggest=1" in r.headers["Location"]
    html = loaded.get(r.headers["Location"]).get_data(as_text=True)
    assert "Suggestions (3-month monthly averages)" in html
    with _db(app) as conn:
        plan = conn.execute("SELECT id, is_active FROM budget_plans").fetchone()
        groceries = conn.execute("SELECT id FROM categories WHERE name = 'Groceries'").fetchone()[0]
        rent = conn.execute("SELECT id FROM categories WHERE name = 'Rent & Housing'").fetchone()[0]
    assert plan["is_active"] == 1
    loaded.post(f"/budgets/plans/{plan['id']}/lines", data={
        f"amount_{groceries}": "120", f"period_{groceries}": "week",
        f"amount_{rent}": "1,800.00", f"period_{rent}": "month",
    })
    with _db(app) as conn:
        lines = {r["category_id"]: (r["amount_cents"], r["period"])
                 for r in conn.execute("SELECT * FROM budget_lines")}
    assert lines == {groceries: (12000, "week"), rent: (180000, "month")}
    for path in ("/budgets", "/budgets?gran=week", "/budgets?gran=year&at=2026-01-01", "/"):
        assert loaded.get(path).status_code == 200
    assert "Budget vs actual" in loaded.get("/budgets").get_data(as_text=True)
    # clearing an amount removes the line; copying a plan copies lines
    loaded.post(f"/budgets/plans/{plan['id']}/lines", data={f"amount_{groceries}": "", f"period_{groceries}": "week"})
    loaded.post("/budgets/plans", data={"name": "Copy", "copy_from": str(plan["id"])})
    with _db(app) as conn:
        assert conn.execute("SELECT COUNT(*) FROM budget_lines").fetchone()[0] == 2
        copy_id = conn.execute("SELECT id FROM budget_plans WHERE name = 'Copy'").fetchone()[0]
    loaded.post(f"/budgets/plans/{copy_id}/activate")
    loaded.post(f"/budgets/plans/{copy_id}/delete")
    with _db(app) as conn:
        assert conn.execute("SELECT is_active FROM budget_plans").fetchone()[0] == 1


def test_settings_change_time_scale(loaded, app):
    r = loaded.post("/settings", data={"week_start": "6", "month_start_day": "15", "year_start_month": "7",
                                       "default_granularity": "fortnight", "default_span": "12",
                                       "currency_symbol": "A$", "fortnight_anchor": "2026-01-08"})
    assert r.status_code == 302
    html = loaded.get("/").get_data(as_text=True)
    assert "Fortnightly" in html and "A$2,393.50" in html
    assert loaded.get("/?gran=month").status_code == 200
    assert "FY27" in loaded.get("/?gran=year&span=1").get_data(as_text=True)


def test_export_and_undo_import(loaded, app):
    csv_text = loaded.get("/export.csv?category=none").get_data(as_text=True)
    assert csv_text.splitlines()[0].startswith("Date,Account")
    assert "MYSTERY SHOP" in csv_text and len(csv_text.splitlines()) == 2
    with _db(app) as conn:
        import_id = conn.execute("SELECT id FROM imports").fetchone()[0]
    loaded.post(f"/imports/{import_id}/undo")
    with _db(app) as conn:
        assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0


def test_accounts_crud(loaded, app):
    loaded.post("/accounts", data={"name": "Savings", "kind": "savings", "opening_balance": "1,000"})
    with _db(app) as conn:
        acct = conn.execute("SELECT * FROM accounts WHERE name = 'Savings'").fetchone()
    assert acct["opening_balance_cents"] == 100000
    loaded.post(f"/accounts/{acct['id']}/edit", data={"name": "Rainy day", "kind": "savings", "opening_balance": "5"})
    assert b"Rainy day" in loaded.get("/accounts").data
    assert loaded.get("/").status_code == 200  # two accounts: combined line + legend
    loaded.post(f"/accounts/{acct['id']}/delete")
    with _db(app) as conn:
        assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 1
