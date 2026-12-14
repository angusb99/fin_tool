"""HTTP routes."""
from __future__ import annotations

import csv
import io
import re
import secrets
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from flask import (Blueprint, Response, abort, current_app, flash, jsonify, redirect, render_template,
                   request, url_for)

from . import budgets as budget_mod
from . import importer, llm, reports
from . import today as get_today
from .categorise import Rule, recategorise, set_manual_category, validate_rule
from .db import get_db, set_setting
from .periods import (GRAN_NOUN, GRANULARITIES, PER_YEAR, DateRange, PeriodConfig, build_range, period_containing, shift)
from .templating import current_settings

bp = Blueprint("main", __name__)

ACCOUNT_KINDS = [("everyday", "Everyday / transaction"), ("savings", "Savings"), ("credit", "Credit card"),
                 ("loan", "Loan / mortgage"), ("investment", "Investment"), ("other", "Other")]
KIND_LABELS = {"expense": "Spending", "income": "Income", "transfer": "Transfers (ignored in totals)"}
PAGE_SIZE = 100
TOKEN_RE = re.compile(r"^[0-9a-f]{32}$")


# --- helpers ---------------------------------------------------------------------------

def cfg() -> PeriodConfig:
    return PeriodConfig.from_settings(current_settings())


def _date_arg(name: str, source=None) -> Optional[date]:
    value = (source or request.args).get(name, "")
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _int_arg(name: str, source=None) -> Optional[int]:
    value = (source or request.args).get(name, "")
    return int(value) if str(value).isdigit() else None


def data_bounds(conn: sqlite3.Connection, account_id: Optional[int] = None) -> Tuple[Optional[date], Optional[date]]:
    sql = "SELECT MIN(date), MAX(date) FROM transactions"
    row = conn.execute(sql + (" WHERE account_id = ?" if account_id else ""),
                       (account_id,) if account_id else ()).fetchone()
    return (date.fromisoformat(row[0]) if row[0] else None, date.fromisoformat(row[1]) if row[1] else None)


def range_from_request(conn: sqlite3.Connection, account_id: Optional[int]) -> DateRange:
    s = current_settings()
    gran = request.args.get("gran") or s.get("default_granularity", "month")
    span = request.args.get("span") or s.get("default_span", "6")
    anchor = _date_arg("at") or get_today()
    lo, hi = data_bounds(conn, account_id)
    return build_range(gran, span, anchor, cfg(), _date_arg("from"), _date_arg("to"), lo, hi)


def range_nav(rng: DateRange) -> Dict[str, Optional[str]]:
    """Query-string values for the previous / next / current window."""
    c = cfg()
    if rng.span == "all":
        return {}
    if rng.span == "custom":
        days = rng.days
        return {
            "prev": {"from": (rng.start - timedelta(days=days)).isoformat(),
                     "to": (rng.start - timedelta(days=1)).isoformat()},
            "next": {"from": rng.end.isoformat(), "to": (rng.end + timedelta(days=days - 1)).isoformat()},
        }
    n = len(rng.periods)
    last = rng.periods[-1].natural_start
    return {
        "prev": {"at": shift(last, rng.gran, c, -n).isoformat()},
        "next": {"at": shift(last, rng.gran, c, n).isoformat()},
        "is_current": rng.periods[-1].contains(get_today()),
    }


def categories_by_kind(conn: sqlite3.Connection) -> List[Tuple[str, List[sqlite3.Row]]]:
    rows = conn.execute("SELECT * FROM categories ORDER BY name").fetchall()
    return [(KIND_LABELS[k], [r for r in rows if r["kind"] == k]) for k in ("expense", "income", "transfer")]


def accounts_list(conn: sqlite3.Connection) -> List[sqlite3.Row]:
    return conn.execute("SELECT * FROM accounts ORDER BY id").fetchall()


def account_slots(accounts: List[sqlite3.Row]) -> Dict[int, int]:
    """Stable chart colour slot per account (slot 1 is reserved for the combined total)."""
    if len(accounts) == 1:
        return {accounts[0]["id"]: 1}
    return {a["id"]: min(8, i + 2) for i, a in enumerate(accounts)}


def _pct_change(now: int, before: int) -> Optional[float]:
    if not before:
        return None
    return (now - before) / abs(before)


# --- dashboard -------------------------------------------------------------------------

@bp.route("/")
def dashboard():
    conn = get_db()
    today = get_today()
    accounts = accounts_list(conn)
    if not accounts:
        return render_template("welcome.html")
    account_id = _int_arg("account")
    rng = range_from_request(conn, account_id)
    c = cfg()
    rows = reports.fetch_rows(conn, rng.start, rng.end, account_id)
    prev_start, prev_end = rng.previous(c)
    prev_rows = reports.fetch_rows(conn, prev_start, prev_end, account_id)
    totals, prev_totals = reports.totals(rows), reports.totals(prev_rows)
    # only compare when the earlier window is fully covered by imported history
    data_min, _ = data_bounds(conn, account_id)
    comparable = data_min is not None and data_min <= prev_start
    deltas = {"income": _pct_change(totals.income, prev_totals.income) if comparable else None,
              "spending": _pct_change(totals.spending, prev_totals.spending) if comparable else None}
    flows = reports.cashflow(rows, rng.periods)
    categories = reports.by_category(rows, "expense")
    income_categories = reports.by_category(rows, "income")
    merchants = reports.top_merchants(rows)

    # balances
    shown = [a for a in accounts if not account_id or a["id"] == account_id]
    slots = account_slots(accounts)
    series = reports.balance_series(conn, shown, rng.start, rng.end)
    for s in series["series"]:
        s["slot"] = slots[s["id"]]
    if len(series["series"]) > 1:
        total_vals = []
        for i in range(len(series["dates"])):
            vals = [s["values"][i] for s in series["series"] if s["values"][i] is not None]
            total_vals.append(round(sum(vals), 2) if vals else None)
        series["series"].insert(0, {"id": 0, "name": "All accounts", "slot": 1, "values": total_vals})
    as_of = min(rng.end, today + timedelta(days=1)) - timedelta(days=1)
    account_balances = []
    for a in shown:
        daily = reports.daily_balances(conn, a["id"])
        account_balances.append({"account": a, "balance": reports.balance_on(daily, as_of),
                                 "slot": slots[a["id"]]})
    total_balance = sum(b["balance"] or 0 for b in account_balances)

    # budget for the current (or last) period in view
    focus_day = min(max(today, rng.start), rng.end - timedelta(days=1))
    plan = budget_mod.active_plan(conn)
    budget = None
    if plan:
        budget = budget_mod.status(conn, plan["id"], period_containing(focus_day, rng.gran, c), today, account_id)

    n_periods = max(1, sum(p.fraction for p in rng.periods))
    cash_chart = {
        "categories": [f["period"].label for f in flows],
        "titles": [f["period"].long_label for f in flows],
        "series": [
            {"name": "Income", "slot": 1, "values": [f["income"] / 100 for f in flows]},
            {"name": "Spending", "slot": 2, "values": [f["spending"] / 100 for f in flows]},
        ],
        "extra": [{"name": "Net", "values": [f["net"] / 100 for f in flows]}],
    }
    top_n = 8
    cat_items = categories[:top_n]
    other = categories[top_n:]
    if other:
        cat_items = cat_items + [{"category_id": "other", "name": f"Other ({len(other)} categories)",
                                  "total": sum(o["total"] for o in other), "count": sum(o["count"] for o in other)}]
    n = len(rng.periods)
    if rng.span in ("all", "custom"):
        compare_label = f"vs the {rng.days} days before"
    else:
        compare_label = f"vs previous {n if n > 1 else ''} {GRAN_NOUN[rng.gran]}{'s' if n > 1 else ''}".replace("  ", " ")
    return render_template(
        "dashboard.html", compare_label=compare_label,
        rng=rng, nav=range_nav(rng), accounts=accounts, account_id=account_id,
        totals=totals, prev_totals=prev_totals,
        deltas=deltas,
        avg_spending=totals.spending / n_periods,
        flows=flows, cash_chart=cash_chart, categories=categories, cat_items=cat_items,
        income_categories=income_categories, merchants=merchants,
        balance_chart=series, account_balances=account_balances, total_balance=total_balance, as_of=as_of,
        budget=budget, plan=plan, has_rows=bool(rows),
    )


# --- transactions ----------------------------------------------------------------------

def txn_filter(args) -> Tuple[str, list, Dict]:
    where, params = ["1=1"], []
    f = {k: args.get(k, "") for k in ("q", "account", "category", "kind", "from", "to", "source", "import",
                                      "merchant", "rule", "sort")}
    if f["q"]:
        where.append("(t.description LIKE ? OR t.merchant LIKE ? OR t.notes LIKE ?)")
        like = f"%{f['q']}%"
        params += [like, like, like]
    if f["account"].isdigit():
        where.append("t.account_id = ?")
        params.append(int(f["account"]))
    if f["category"] == "none":
        where.append("t.category_id IS NULL")
    elif f["category"].isdigit():
        where.append("t.category_id = ?")
        params.append(int(f["category"]))
    if f["kind"] == "expense":
        where.append("(c.kind = 'expense' OR (c.kind IS NULL AND t.amount_cents < 0))")
    elif f["kind"] == "income":
        where.append("(c.kind = 'income' OR (c.kind IS NULL AND t.amount_cents > 0))")
    elif f["kind"] == "transfer":
        where.append("c.kind = 'transfer'")
    for key, op in (("from", ">="), ("to", "<=")):
        if f[key]:
            try:
                where.append(f"t.date {op} ?")
                params.append(date.fromisoformat(f[key]).isoformat())
            except ValueError:
                pass
    if f["source"] in ("manual", "rule", "learned"):
        where.append("t.category_source = ?")
        params.append(f["source"])
    elif f["source"] == "auto":
        where.append("t.category_source IN ('rule', 'learned')")
    if f["import"].isdigit():
        where.append("t.import_id = ?")
        params.append(int(f["import"]))
    if f["merchant"]:
        where.append("t.merchant_key = ?")
        params.append(f["merchant"])
    if f["rule"].isdigit():
        where.append("t.rule_id = ?")
        params.append(int(f["rule"]))
    return " AND ".join(where), params, f


SORTS = {
    "date_desc": "t.date DESC, t.seq DESC",
    "date_asc": "t.date ASC, t.seq ASC",
    "amount_asc": "t.amount_cents ASC",
    "amount_desc": "t.amount_cents DESC",
}


@bp.route("/transactions")
def transactions():
    conn = get_db()
    where, params, f = txn_filter(request.args)
    base = reports.TXN_SELECT + " WHERE " + where
    agg = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(CASE WHEN t.amount_cents > 0 THEN t.amount_cents END), 0), "
        "COALESCE(SUM(CASE WHEN t.amount_cents < 0 THEN t.amount_cents END), 0) "
        "FROM transactions t LEFT JOIN categories c ON c.id = t.category_id WHERE " + where, params
    ).fetchone()
    count, money_in, money_out = agg[0], agg[1], agg[2]
    page = max(1, _int_arg("page") or 1)
    pages = max(1, -(-count // PAGE_SIZE))
    page = min(page, pages)
    order = SORTS.get(f["sort"], SORTS["date_desc"])
    rows = conn.execute(f"{base} ORDER BY {order} LIMIT ? OFFSET ?",
                        params + [PAGE_SIZE, (page - 1) * PAGE_SIZE]).fetchall()
    return render_template(
        "transactions.html", rows=rows, f=f, count=count, money_in=money_in, money_out=money_out,
        page=page, pages=pages, accounts=accounts_list(conn), cat_groups=categories_by_kind(conn),
    )


@bp.post("/api/transactions/<int:txn_id>")
def api_update_transaction(txn_id: int):
    conn = get_db()
    txn = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
    if not txn:
        abort(404)
    data = request.get_json(silent=True) or {}
    resp: Dict = {"ok": True, "id": txn_id}
    if "notes" in data:
        conn.execute("UPDATE transactions SET notes = ? WHERE id = ?", (str(data["notes"])[:500], txn_id))
    if "category_id" in data:
        cat_id = data["category_id"]
        cat_id = int(cat_id) if cat_id not in (None, "", "auto") else None
        if cat_id is not None and not conn.execute("SELECT 1 FROM categories WHERE id = ?", (cat_id,)).fetchone():
            return jsonify({"ok": False, "error": "Unknown category"}), 400
        resp["propagated"] = set_manual_category(conn, [txn_id], cat_id)
        row = conn.execute(
            "SELECT t.category_id, t.category_source, t.merchant, t.merchant_key, c.name FROM transactions t "
            "LEFT JOIN categories c ON c.id = t.category_id WHERE t.id = ?", (txn_id,)).fetchone()
        resp.update(category_id=row["category_id"], category_name=row["name"], source=row["category_source"],
                    merchant=row["merchant"], merchant_key=row["merchant_key"])
        resp["rule_exists"] = bool(conn.execute(
            "SELECT 1 FROM rules WHERE is_builtin = 0 AND lower(pattern) = lower(?) AND category_id = ?",
            (row["merchant"], row["category_id"])).fetchone())
        resp["merchant_rows"] = [
            {"id": r["id"], "category_id": r["category_id"], "source": r["category_source"]}
            for r in conn.execute("SELECT id, category_id, category_source FROM transactions WHERE merchant_key = ?",
                                  (row["merchant_key"],))
        ]
    conn.commit()
    return jsonify(resp)


@bp.post("/api/transactions/bulk")
def api_bulk_update():
    conn = get_db()
    data = request.get_json(silent=True) or {}
    ids = [int(i) for i in data.get("ids", []) if str(i).isdigit()]
    cat = data.get("category_id")
    cat_id = int(cat) if cat not in (None, "", "auto") else None
    propagated = set_manual_category(conn, ids, cat_id)
    conn.commit()
    return jsonify({"ok": True, "updated": len(ids), "propagated": propagated})


@bp.route("/export.csv")
def export_csv():
    conn = get_db()
    where, params, _ = txn_filter(request.args)
    rows = conn.execute(reports.TXN_SELECT + " WHERE " + where + " ORDER BY t.date, t.seq", params)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Date", "Account", "Description", "Merchant", "Amount", "Balance", "Category", "Category type",
                "Categorised by", "Notes"])
    for r in rows:
        w.writerow([r["date"], r["account_name"], r["description"], r["merchant"], f"{r['amount_cents'] / 100:.2f}",
                    "" if r["balance_cents"] is None else f"{r['balance_cents'] / 100:.2f}",
                    r["category_name"] or "", r["category_kind"] or "", r["category_source"] or "", r["notes"]])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=transactions.csv"})


# --- review (fast categorisation by merchant) ----------------------------------------------

@bp.route("/review")
def review():
    conn = get_db()
    groups = conn.execute(
        "SELECT merchant_key, MIN(merchant) AS merchant, COUNT(*) AS n, SUM(amount_cents) AS total, "
        "MIN(date) AS first, MAX(date) AS last, MAX(description) AS sample "
        "FROM transactions WHERE category_id IS NULL GROUP BY merchant_key "
        "ORDER BY n DESC, ABS(SUM(amount_cents)) DESC"
    ).fetchall()
    auto_count = conn.execute(
        "SELECT COUNT(*) FROM transactions WHERE category_source IN ('rule', 'learned')").fetchone()[0]
    ai = llm.resolve(current_settings(), current_app.config["LLM_KEY_DIR"])
    return render_template("review.html", groups=groups, cat_groups=categories_by_kind(conn), auto_count=auto_count,
                           ai=ai, ai_limit=llm.MAX_MERCHANTS)


@bp.post("/api/review/suggest")
def api_review_suggest():
    """Ask Claude to suggest categories for uncategorised merchants. Saves nothing."""
    conn = get_db()
    settings = current_settings()
    ai = llm.resolve(settings, current_app.config["LLM_KEY_DIR"])
    if not ai:
        return jsonify({"ok": False, "error": "Add an API key in Settings first."}), 400
    data = request.get_json(silent=True) or {}
    wanted = data.get("merchant_keys")
    rows = conn.execute(
        "SELECT merchant_key, MIN(merchant) AS merchant, COUNT(*) AS n, SUM(amount_cents) AS total, "
        "MAX(description) AS sample FROM transactions WHERE category_id IS NULL GROUP BY merchant_key "
        "ORDER BY n DESC, ABS(SUM(amount_cents)) DESC"
    ).fetchall()
    if isinstance(wanted, list):
        wanted = {str(k) for k in wanted}
        rows = [r for r in rows if r["merchant_key"] in wanted]
    merchants = [llm.Merchant(r["merchant_key"], r["merchant"], r["sample"], r["n"], r["total"]) for r in rows]
    categories = [llm.Category(r["id"], r["name"], r["kind"])
                  for r in conn.execute("SELECT id, name, kind FROM categories ORDER BY kind, name")]
    try:
        suggestions = llm.suggest(merchants, categories, ai, settings.get("currency_symbol", "$"))
    except llm.LLMError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502
    return jsonify({
        "ok": True,
        "asked": min(len(merchants), llm.MAX_MERCHANTS),
        "total": len(merchants),
        "provider": ai.provider.label,
        "model": ai.model,
        "suggestions": [s.__dict__ for s in suggestions],
    })


@bp.post("/api/review")
def api_review():
    conn = get_db()
    data = request.get_json(silent=True) or {}
    key = data.get("merchant_key", "")
    cat_id = data.get("category_id")
    if not key or not str(cat_id).isdigit():
        return jsonify({"ok": False, "error": "Pick a category"}), 400
    cat_id = int(cat_id)
    ids = [r[0] for r in conn.execute(
        "SELECT id FROM transactions WHERE merchant_key = ? AND category_id IS NULL", (key,))]
    set_manual_category(conn, ids, cat_id)
    created_rule = None
    if data.get("create_rule"):
        pattern = (data.get("pattern") or "").strip()
        if pattern:
            cur = conn.execute(
                "INSERT INTO rules(pattern, match_type, field, direction, category_id, priority) "
                "VALUES (?, 'contains', 'description', 'any', ?, 100)", (pattern, cat_id))
            created_rule = cur.lastrowid
            recategorise(conn)
    conn.commit()
    remaining = conn.execute("SELECT COUNT(*) FROM transactions WHERE category_id IS NULL").fetchone()[0]
    return jsonify({"ok": True, "updated": len(ids), "rule_id": created_rule, "remaining": remaining})


# --- import ----------------------------------------------------------------------------------

def _upload_path(token: str) -> Path:
    if not TOKEN_RE.match(token or ""):
        abort(400)
    return Path(current_app.config["UPLOAD_DIR"]) / f"{token}.csv"


@bp.route("/import", methods=["GET"])
def import_page():
    conn = get_db()
    history = conn.execute(
        "SELECT i.*, a.name AS account_name FROM imports i JOIN accounts a ON a.id = i.account_id "
        "ORDER BY i.id DESC LIMIT 20").fetchall()
    return render_template("import.html", accounts=accounts_list(conn), account_kinds=ACCOUNT_KINDS, history=history)


@bp.post("/import/preview")
def import_preview():
    conn = get_db()
    form = request.form
    token = form.get("token", "")
    filename = form.get("filename", "")
    upload = request.files.get("file")
    if upload and upload.filename:
        token = secrets.token_hex(16)
        filename = Path(upload.filename).name
        _upload_path(token).write_bytes(upload.read())
    if not token:
        flash("Choose a CSV file to import.", "error")
        return redirect(url_for("main.import_page"))
    path = _upload_path(token)
    if not path.exists():
        flash("That upload has expired - please choose the file again.", "error")
        return redirect(url_for("main.import_page"))
    try:
        raw_rows = importer.read_rows(importer.decode(path.read_bytes()))
    except importer.ImportError_ as exc:
        flash(str(exc), "error")
        return redirect(url_for("main.import_page"))
    mapping = importer.Mapping.from_form(form) if form.get("remap") else importer.detect_mapping(raw_rows)
    problems = importer.mapping_problems(mapping)
    result = importer.parse(raw_rows, mapping) if not problems else importer.ParseResult()

    account_choice = form.get("account_id", "")
    account_id = int(account_choice) if account_choice.isdigit() else None
    existing = importer.existing_fingerprints(conn, account_id)
    duplicates = sum(1 for r in result.rows if r.fingerprint in existing)

    from .categorise import Categoriser
    engine = Categoriser(conn)
    names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM categories")}
    preview = []
    for r in list(reversed(result.rows))[:25]:
        cat, _src, _rule = engine.categorise(r.description, r.merchant, r.merchant_key, r.amount_cents)
        preview.append({"row": r, "category": names.get(cat), "duplicate": r.fingerprint in existing})
    auto = sum(1 for r in result.rows
               if engine.categorise(r.description, r.merchant, r.merchant_key, r.amount_cents)[0] is not None)

    width = max(len(r) for r in raw_rows)
    if mapping.has_header:
        columns = [(raw_rows[0][i] if i < len(raw_rows[0]) else "") or f"Column {i + 1}" for i in range(width)]
    else:
        columns = [f"Column {i + 1}" for i in range(width)]
    return render_template(
        "import_preview.html", token=token, filename=filename, mapping=mapping, problems=problems,
        result=result, preview=preview, duplicates=duplicates, auto=auto, columns=columns,
        raw_sample=raw_rows[:6], date_formats=importer.DATE_FORMATS, accounts=accounts_list(conn),
        account_kinds=ACCOUNT_KINDS, form=form, account_id=account_id,
    )


@bp.post("/import/commit")
def import_commit():
    conn = get_db()
    form = request.form
    path = _upload_path(form.get("token", ""))
    if not path.exists():
        flash("That upload has expired - please choose the file again.", "error")
        return redirect(url_for("main.import_page"))
    account_choice = form.get("account_id", "")
    if account_choice.isdigit():
        account_id = int(account_choice)
    else:
        name = form.get("new_account_name", "").strip()
        if not name:
            flash("Give the new account a name.", "error")
            return redirect(url_for("main.import_page"))
        row = conn.execute("SELECT id FROM accounts WHERE name = ?", (name,)).fetchone()
        if row:
            account_id = row["id"]
        else:
            account_id = conn.execute("INSERT INTO accounts(name, kind) VALUES (?, ?)",
                                      (name, form.get("new_account_kind", "everyday"))).lastrowid
    mapping = importer.Mapping.from_form(form)
    try:
        summary = importer.import_file(conn, account_id, path.read_bytes(), form.get("filename", ""), mapping)
    except importer.ImportError_ as exc:
        conn.rollback()
        flash(str(exc), "error")
        return redirect(url_for("main.import_page"))
    path.unlink(missing_ok=True)
    flash(f"Imported {summary.added} new transactions"
          + (f" ({summary.duplicates} already imported were skipped)" if summary.duplicates else "")
          + (f". {summary.uncategorised} need a category." if summary.uncategorised else ". All categorised."),
          "success")
    if summary.uncategorised:
        return redirect(url_for("main.review"))
    return redirect(url_for("main.transactions", **({"import": summary.import_id} if summary.added else {})))


@bp.post("/imports/<int:import_id>/undo")
def undo_import(import_id: int):
    conn = get_db()
    n = conn.execute("SELECT rows_added FROM imports WHERE id = ?", (import_id,)).fetchone()
    conn.execute("DELETE FROM transactions WHERE import_id = ?", (import_id,))
    conn.execute("DELETE FROM imports WHERE id = ?", (import_id,))
    conn.commit()
    flash(f"Import undone - removed {n[0] if n else 0} transactions.", "success")
    return redirect(request.referrer or url_for("main.import_page"))


# --- accounts ----------------------------------------------------------------------------------

@bp.route("/accounts")
def accounts():
    conn = get_db()
    out = []
    for a in accounts_list(conn):
        stats = conn.execute("SELECT COUNT(*) AS n, MIN(date) AS first, MAX(date) AS last, "
                             "SUM(balance_cents IS NOT NULL) AS with_bal FROM transactions WHERE account_id = ?",
                             (a["id"],)).fetchone()
        daily = reports.daily_balances(conn, a["id"])
        out.append({"a": a, "stats": stats, "balance": reports.balance_on(daily, get_today()) if daily
                    else a["opening_balance_cents"]})
    history = conn.execute(
        "SELECT i.*, a.name AS account_name FROM imports i JOIN accounts a ON a.id = i.account_id "
        "ORDER BY i.id DESC").fetchall()
    return render_template("accounts.html", accounts=out, kinds=ACCOUNT_KINDS, history=history)


def _cents(value: str) -> int:
    try:
        return importer.parse_amount(value or "0") or 0
    except ValueError:
        return 0


@bp.post("/accounts")
def account_create():
    conn = get_db()
    name = request.form.get("name", "").strip()
    if not name:
        flash("Account name is required.", "error")
    else:
        try:
            conn.execute("INSERT INTO accounts(name, kind, opening_balance_cents) VALUES (?, ?, ?)",
                         (name, request.form.get("kind", "everyday"), _cents(request.form.get("opening_balance"))))
            conn.commit()
            flash(f"Added account “{name}”.", "success")
        except sqlite3.IntegrityError:
            flash("An account with that name already exists.", "error")
    return redirect(url_for("main.accounts"))


@bp.post("/accounts/<int:account_id>/edit")
def account_edit(account_id: int):
    conn = get_db()
    try:
        conn.execute("UPDATE accounts SET name = ?, kind = ?, opening_balance_cents = ? WHERE id = ?",
                     (request.form.get("name", "").strip() or "Account", request.form.get("kind", "everyday"),
                      _cents(request.form.get("opening_balance")), account_id))
        conn.commit()
        flash("Account saved.", "success")
    except sqlite3.IntegrityError:
        flash("An account with that name already exists.", "error")
    return redirect(url_for("main.accounts"))


@bp.post("/accounts/<int:account_id>/delete")
def account_delete(account_id: int):
    conn = get_db()
    conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
    conn.commit()
    flash("Account and its transactions deleted.", "success")
    return redirect(url_for("main.accounts"))


# --- categories & rules ------------------------------------------------------------------------

@bp.route("/categories")
def categories():
    conn = get_db()
    cats = conn.execute(
        "SELECT c.*, COUNT(t.id) AS n, COALESCE(SUM(t.amount_cents), 0) AS total FROM categories c "
        "LEFT JOIN transactions t ON t.category_id = c.id GROUP BY c.id ORDER BY c.kind, c.name").fetchall()
    rules = conn.execute(
        "SELECT r.*, c.name AS category_name, (SELECT COUNT(*) FROM transactions t WHERE t.rule_id = r.id) AS hits "
        "FROM rules r JOIN categories c ON c.id = r.category_id ORDER BY r.is_builtin, r.priority DESC, r.id"
    ).fetchall()
    return render_template("categories.html", cats=cats, rules=rules, cat_groups=categories_by_kind(conn),
                           kind_labels=KIND_LABELS)


@bp.post("/categories")
def category_create():
    conn = get_db()
    name = request.form.get("name", "").strip()
    kind = request.form.get("kind", "expense")
    if not name or kind not in KIND_LABELS:
        flash("Category needs a name and type.", "error")
    else:
        try:
            conn.execute("INSERT INTO categories(name, kind) VALUES (?, ?)", (name, kind))
            conn.commit()
            flash(f"Added category “{name}”.", "success")
        except sqlite3.IntegrityError:
            flash("A category with that name already exists.", "error")
    return redirect(url_for("main.categories"))


@bp.post("/categories/<int:cat_id>/edit")
def category_edit(cat_id: int):
    conn = get_db()
    kind = request.form.get("kind", "expense")
    try:
        conn.execute("UPDATE categories SET name = ?, kind = ? WHERE id = ?",
                     (request.form.get("name", "").strip() or "Unnamed", kind if kind in KIND_LABELS else "expense",
                      cat_id))
        conn.commit()
        flash("Category saved.", "success")
    except sqlite3.IntegrityError:
        flash("A category with that name already exists.", "error")
    return redirect(url_for("main.categories"))


@bp.post("/categories/<int:cat_id>/delete")
def category_delete(cat_id: int):
    conn = get_db()
    move_to = _int_arg("move_to", request.form)
    if move_to and move_to != cat_id:
        conn.execute("UPDATE transactions SET category_id = ? WHERE category_id = ?", (move_to, cat_id))
        conn.execute("UPDATE rules SET category_id = ? WHERE category_id = ?", (move_to, cat_id))
    affected = [r[0] for r in conn.execute("SELECT id FROM transactions WHERE category_id = ?", (cat_id,))]
    conn.execute("UPDATE transactions SET category_id = NULL, category_source = NULL, rule_id = NULL "
                 "WHERE category_id = ?", (cat_id,))
    conn.execute("DELETE FROM categories WHERE id = ?", (cat_id,))
    recategorise(conn, ids=affected)
    conn.commit()
    flash("Category deleted" + (" and its transactions moved." if move_to else "."), "success")
    return redirect(url_for("main.categories"))


def _rule_from_form(form) -> Tuple[Optional[dict], Optional[str]]:
    data = {
        "pattern": form.get("pattern", "").strip(),
        "match_type": form.get("match_type", "contains"),
        "field": form.get("field", "description"),
        "direction": form.get("direction", "any"),
        "category_id": _int_arg("category_id", form),
        "priority": _int_arg("priority", form) or 100,
    }
    if data["match_type"] not in ("contains", "starts_with", "exact", "regex"):
        return None, "Unknown match type."
    if data["field"] not in ("description", "merchant") or data["direction"] not in ("any", "debit", "credit"):
        return None, "Invalid rule options."
    if not data["category_id"]:
        return None, "Choose a category."
    err = validate_rule(data["pattern"], data["match_type"])
    return (None, err) if err else (data, None)


@bp.post("/rules")
def rule_create():
    conn = get_db()
    data, err = _rule_from_form(request.form)
    if err:
        flash(err, "error")
        return redirect(url_for("main.categories") + "#rules")
    conn.execute("INSERT INTO rules(pattern, match_type, field, direction, category_id, priority) "
                 "VALUES (:pattern, :match_type, :field, :direction, :category_id, :priority)", data)
    changed = recategorise(conn)
    conn.commit()
    flash(f"Rule added - {changed} transactions re-categorised.", "success")
    return redirect(url_for("main.categories") + "#rules")


@bp.post("/rules/<int:rule_id>/edit")
def rule_edit(rule_id: int):
    conn = get_db()
    data, err = _rule_from_form(request.form)
    if err:
        flash(err, "error")
        return redirect(url_for("main.categories") + "#rules")
    data["id"] = rule_id
    conn.execute("UPDATE rules SET pattern = :pattern, match_type = :match_type, field = :field, "
                 "direction = :direction, category_id = :category_id, priority = :priority WHERE id = :id", data)
    changed = recategorise(conn)
    conn.commit()
    flash(f"Rule saved - {changed} transactions re-categorised.", "success")
    return redirect(url_for("main.categories") + "#rules")


@bp.post("/rules/<int:rule_id>/delete")
def rule_delete(rule_id: int):
    conn = get_db()
    conn.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
    changed = recategorise(conn)
    conn.commit()
    flash(f"Rule deleted - {changed} transactions re-categorised.", "success")
    return redirect(url_for("main.categories") + "#rules")


@bp.post("/rules/rerun")
def rules_rerun():
    conn = get_db()
    changed = recategorise(conn)
    conn.commit()
    flash(f"Re-ran categorisation - {changed} transactions changed (manual choices are never touched).", "success")
    return redirect(request.referrer or url_for("main.categories"))


@bp.post("/api/rules")
def api_rule_create():
    conn = get_db()
    data, err = _rule_from_form(request.get_json(silent=True) or {})
    if err:
        return jsonify({"ok": False, "error": err}), 400
    rule_id = conn.execute("INSERT INTO rules(pattern, match_type, field, direction, category_id, priority) "
                           "VALUES (:pattern, :match_type, :field, :direction, :category_id, :priority)",
                           data).lastrowid
    changed = recategorise(conn)
    conn.commit()
    return jsonify({"ok": True, "rule_id": rule_id, "changed": changed})


@bp.get("/api/rules/test")
def api_rule_test():
    conn = get_db()
    args = request.args
    pattern, match_type = args.get("pattern", ""), args.get("match_type", "contains")
    err = validate_rule(pattern, match_type)
    if err:
        return jsonify({"ok": False, "error": err})
    rule = Rule(0, pattern, match_type, args.get("field", "description"), args.get("direction", "any"), 0, 0)
    matches = []
    for r in conn.execute(reports.TXN_SELECT + " ORDER BY t.date DESC"):
        if rule.matches(r["description"], r["merchant"], r["amount_cents"]):
            matches.append(r)
    samples = [{"date": r["date"], "merchant": r["merchant"], "amount": r["amount_cents"] / 100,
                "category": r["category_name"] or "Uncategorised", "manual": r["category_source"] == "manual"}
               for r in matches[:8]]
    return jsonify({"ok": True, "count": len(matches),
                    "manual": sum(1 for r in matches if r["category_source"] == "manual"), "samples": samples})


# --- budgets ----------------------------------------------------------------------------------

@bp.route("/budgets")
def budgets():
    conn = get_db()
    plans = conn.execute("SELECT * FROM budget_plans ORDER BY name").fetchall()
    plan_id = _int_arg("plan")
    plan = None
    if plan_id:
        plan = conn.execute("SELECT * FROM budget_plans WHERE id = ?", (plan_id,)).fetchone()
    if not plan:
        plan = budget_mod.active_plan(conn)
    c = cfg()
    today = get_today()
    gran = request.args.get("gran") or current_settings().get("default_granularity", "month")
    if gran not in GRANULARITIES:
        gran = "month"
    anchor = _date_arg("at") or today
    period = period_containing(anchor, gran, c)
    account_id = _int_arg("account")
    ctx = {"plans": plans, "plan": plan, "gran": gran, "period": period, "account_id": account_id,
           "accounts": accounts_list(conn), "prev_at": shift(period.start, gran, c, -1).isoformat(),
           "next_at": shift(period.start, gran, c, 1).isoformat(), "is_current": period.contains(today)}
    if not plan:
        return render_template("budgets.html", **ctx)
    status = budget_mod.status(conn, plan["id"], period, today, account_id)
    hist = budget_mod.history(conn, plan["id"], gran, anchor, c, 6 if gran != "week" else 8, account_id)
    lines = {l["category_id"]: l for l in budget_mod.plan_lines(conn, plan["id"])}
    suggestions = budget_mod.suggest(conn, c, today) if request.args.get("suggest") else {}
    cats = conn.execute("SELECT * FROM categories WHERE kind IN ('expense', 'income') ORDER BY kind DESC, name")
    edit_rows = [{"cat": cat, "line": lines.get(cat["id"]), "suggested": suggestions.get(cat["id"])} for cat in cats]
    hist_budget = hist[-1]["budget"] if hist else 0
    hist_chart = {
        "categories": [h["period"].label for h in hist],
        "titles": [h["period"].long_label for h in hist],
        "series": [{"name": "Spent (budgeted categories)", "slot": 1, "values": [h["actual"] / 100 for h in hist]}],
        "reference": {"name": "Budget", "value": hist_budget / 100} if hist_budget else None,
        "extra": [{"name": "Budget", "values": [h["budget"] / 100 for h in hist]}],
    }
    budget_annual = sum(l["amount_cents"] * PER_YEAR[l["period"]] for l in lines.values()
                        if l["category_kind"] == "expense")
    income_annual = sum(l["amount_cents"] * PER_YEAR[l["period"]] for l in lines.values()
                        if l["category_kind"] == "income")
    return render_template("budgets.html", status=status, hist=hist, hist_chart=hist_chart, edit_rows=edit_rows,
                           suggesting=bool(suggestions), budget_annual=budget_annual, income_annual=income_annual,
                           gran_per_year=PER_YEAR, **ctx)


@bp.post("/budgets/plans")
def plan_create():
    conn = get_db()
    name = request.form.get("name", "").strip() or "My budget"
    copy_from = _int_arg("copy_from", request.form)
    try:
        has_active = conn.execute("SELECT 1 FROM budget_plans WHERE is_active = 1").fetchone()
        plan_id = conn.execute("INSERT INTO budget_plans(name, is_active) VALUES (?, ?)",
                               (name, 0 if has_active else 1)).lastrowid
    except sqlite3.IntegrityError:
        flash("A plan with that name already exists.", "error")
        return redirect(url_for("main.budgets"))
    if copy_from:
        conn.execute("INSERT INTO budget_lines(plan_id, category_id, amount_cents, period) "
                     "SELECT ?, category_id, amount_cents, period FROM budget_lines WHERE plan_id = ?",
                     (plan_id, copy_from))
    conn.commit()
    flash(f"Created plan “{name}”.", "success")
    return redirect(url_for("main.budgets", plan=plan_id, **({} if copy_from else {"suggest": 1})))


@bp.post("/budgets/plans/<int:plan_id>/activate")
def plan_activate(plan_id: int):
    conn = get_db()
    conn.execute("UPDATE budget_plans SET is_active = (id = ?)", (plan_id,))
    conn.commit()
    flash("Plan is now active - the dashboard tracks it.", "success")
    return redirect(url_for("main.budgets", plan=plan_id))


@bp.post("/budgets/plans/<int:plan_id>/rename")
def plan_rename(plan_id: int):
    conn = get_db()
    try:
        conn.execute("UPDATE budget_plans SET name = ? WHERE id = ?",
                     (request.form.get("name", "").strip() or "My budget", plan_id))
        conn.commit()
    except sqlite3.IntegrityError:
        flash("A plan with that name already exists.", "error")
    return redirect(url_for("main.budgets", plan=plan_id))


@bp.post("/budgets/plans/<int:plan_id>/delete")
def plan_delete(plan_id: int):
    conn = get_db()
    conn.execute("DELETE FROM budget_plans WHERE id = ?", (plan_id,))
    if not conn.execute("SELECT 1 FROM budget_plans WHERE is_active = 1").fetchone():
        conn.execute("UPDATE budget_plans SET is_active = 1 WHERE id = (SELECT MIN(id) FROM budget_plans)")
    conn.commit()
    flash("Plan deleted.", "success")
    return redirect(url_for("main.budgets"))


@bp.post("/budgets/plans/<int:plan_id>/lines")
def plan_save_lines(plan_id: int):
    conn = get_db()
    form = request.form
    saved = 0
    for cat in conn.execute("SELECT id FROM categories"):
        cid = cat["id"]
        if f"amount_{cid}" not in form:
            continue
        raw = form.get(f"amount_{cid}", "").strip()
        cadence = form.get(f"period_{cid}", "month")
        cadence = cadence if cadence in GRANULARITIES else "month"
        try:
            cents = importer.parse_amount(raw) if raw else None
        except ValueError:
            cents = None
        if cents is None or cents == 0:
            conn.execute("DELETE FROM budget_lines WHERE plan_id = ? AND category_id = ?", (plan_id, cid))
            continue
        conn.execute(
            "INSERT INTO budget_lines(plan_id, category_id, amount_cents, period) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(plan_id, category_id) DO UPDATE SET amount_cents = excluded.amount_cents, "
            "period = excluded.period", (plan_id, cid, abs(cents), cadence))
        saved += 1
    conn.commit()
    flash(f"Budget saved ({saved} categories).", "success")
    return redirect(url_for("main.budgets", plan=plan_id, gran=form.get("gran") or None,
                            at=form.get("at") or None))


# --- settings ----------------------------------------------------------------------------------

@bp.route("/settings", methods=["GET", "POST"])
def settings():
    conn = get_db()
    if request.method == "POST":
        f = request.form
        clean = {
            "currency_symbol": (f.get("currency_symbol") or "$")[:4],
            "week_start": f.get("week_start", "0") if f.get("week_start", "0") in list("0123456") else "0",
            "month_start_day": str(min(28, max(1, _int_arg("month_start_day", f) or 1))),
            "year_start_month": str(min(12, max(1, _int_arg("year_start_month", f) or 1))),
            "default_granularity": f.get("default_granularity") if f.get("default_granularity") in GRANULARITIES
            else "month",
            "default_span": f.get("default_span") if f.get("default_span") in ("1", "3", "6", "12", "24", "all")
            else "6",
        }
        anchor = _date_arg("fortnight_anchor", f)
        if anchor:
            clean["fortnight_anchor"] = anchor.isoformat()
        for k, v in clean.items():
            set_setting(conn, k, v)
        conn.commit()
        flash("Settings saved.", "success")
        return redirect(url_for("main.settings"))
    keys = {}
    for p in llm.PROVIDERS.values():
        key, source = llm.active_key(current_app.config["LLM_KEY_DIR"], p)
        keys[p.id] = {"source": source, "mask": llm.mask(key) if key else None}
    return render_template("settings.html", ai_providers=llm.PROVIDERS, ai_keys=keys, claude_models=llm.CLAUDE_MODELS,
                           openai_suggestions=llm.OPENAI_MODEL_SUGGESTIONS,
                           ai_ready=llm.resolve(current_settings(), current_app.config["LLM_KEY_DIR"]) is not None)


@bp.post("/settings/ai")
def settings_ai():
    conn = get_db()
    f = request.form
    key_dir = current_app.config["LLM_KEY_DIR"]
    base_url = (f.get("openai_base_url") or "").strip().rstrip("/")
    problem = llm.base_url_problem(base_url)
    new_keys = {}
    for p in llm.PROVIDERS.values():
        key = (f.get(f"{p.id}_api_key") or "").strip()
        if key:
            problem = problem or llm.key_problem(key)
            new_keys[p] = key
    if problem:
        flash(problem, "error")
        return redirect(url_for("main.settings") + "#ai")
    if f.get("llm_provider") in llm.PROVIDERS:
        set_setting(conn, "llm_provider", f["llm_provider"])
    if f.get("llm_model") in llm.CLAUDE_MODELS:
        set_setting(conn, "llm_model", f["llm_model"])
    if "openai_model" in f:
        set_setting(conn, "openai_model", (f.get("openai_model") or "").strip()[:100] or llm.OPENAI.default_model)
    if "openai_base_url" in f:
        set_setting(conn, "openai_base_url", base_url)
    conn.commit()
    for p, key in new_keys.items():
        llm.save_key(key_dir, p, key)
    flash("AI settings saved" + (" (API key stored)." if new_keys else "."), "success")
    return redirect(url_for("main.settings") + "#ai")


@bp.post("/settings/ai/remove")
def settings_ai_remove():
    provider = llm.PROVIDERS.get(request.form.get("provider", ""))
    if provider:
        llm.delete_key(current_app.config["LLM_KEY_DIR"], provider)
        flash(f"{provider.label} API key removed.", "success")
    return redirect(url_for("main.settings") + "#ai")
