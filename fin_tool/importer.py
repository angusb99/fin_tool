"""Bank CSV import: format detection, parsing, chronological ordering and de-duplication.

Handles the common shapes of bank exports:
  * a single signed Amount column, or separate Credit / Debit columns (either sign convention)
  * an optional running Balance column
  * files with or without a header row (e.g. CommBank exports have none)
  * newest-first or oldest-first ordering
  * DD/MM/YYYY (preferred, Australian), ISO, and several other date formats
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
import sqlite3
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Dict, List, Optional, Sequence, Tuple

from .categorise import Categoriser, clean_merchant

DATE_FORMATS = [
    "%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d", "%d-%m-%Y", "%d.%m.%Y", "%Y/%m/%d",
    "%d %b %Y", "%d-%b-%Y", "%d %B %Y", "%d %b %y", "%m/%d/%Y", "%m/%d/%y",
    "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y %H:%M:%S",
]

HEADER_ALIASES = {
    "date": ["date", "transaction date", "posted date", "posting date", "effective date", "value date",
             "processed date", "trans date", "date posted"],
    "description": ["description", "narrative", "details", "transaction details", "memo", "payee",
                    "transaction description", "particulars", "merchant", "reference", "description 1"],
    "amount": ["amount", "value", "transaction amount", "amount (aud)", "net amount"],
    "credit": ["credit", "credits", "deposit", "deposits", "money in", "credit amount", "paid in", "in"],
    "debit": ["debit", "debits", "withdrawal", "withdrawals", "money out", "debit amount", "paid out", "out"],
    "balance": ["balance", "running balance", "account balance", "closing balance"],
}

ROLES = ("date", "description", "amount", "credit", "debit", "balance")


class ImportError_(ValueError):
    """Raised for a file that can't be imported at all."""


@dataclass
class Mapping:
    has_header: bool = True
    date: Optional[int] = None
    description: Optional[int] = None
    amount: Optional[int] = None
    credit: Optional[int] = None
    debit: Optional[int] = None
    balance: Optional[int] = None
    date_format: str = "%d/%m/%Y"
    invert: bool = False  # flip signs (e.g. credit-card exports where purchases are positive)

    def as_dict(self) -> Dict:
        return asdict(self)

    @classmethod
    def from_form(cls, form) -> "Mapping":
        def col(name: str) -> Optional[int]:
            v = form.get(name, "")
            return int(v) if str(v).lstrip("-").isdigit() and int(v) >= 0 else None

        return cls(
            has_header=form.get("has_header") in ("1", "on", "true", True),
            date=col("col_date"), description=col("col_description"), amount=col("col_amount"),
            credit=col("col_credit"), debit=col("col_debit"), balance=col("col_balance"),
            date_format=form.get("date_format") or "%d/%m/%Y",
            invert=form.get("invert") in ("1", "on", "true", True),
        )


@dataclass
class ParsedRow:
    line_no: int
    date: date
    description: str
    amount_cents: int
    balance_cents: Optional[int]
    seq: int = 0
    fingerprint: str = ""
    merchant: str = ""
    merchant_key: str = ""


@dataclass
class ParseResult:
    rows: List[ParsedRow] = field(default_factory=list)
    errors: List[Tuple[int, str]] = field(default_factory=list)
    order: str = "unknown"  # 'newest_first' | 'oldest_first'

    @property
    def date_min(self) -> Optional[date]:
        return min((r.date for r in self.rows), default=None)

    @property
    def date_max(self) -> Optional[date]:
        return max((r.date for r in self.rows), default=None)


# --- low-level parsing ---------------------------------------------------------

def decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ImportError_("Could not decode file - is it a text CSV?")


def read_rows(text: str) -> List[List[str]]:
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = [
        [cell.strip() for cell in row]
        for row in csv.reader(io.StringIO(text), dialect)
        if any(cell.strip() for cell in row)
    ]
    if not rows:
        raise ImportError_("The file is empty.")
    return rows


_AMOUNT_JUNK = re.compile(r"[\s$€£¥,+]|AUD|NZD|USD", re.IGNORECASE)


def parse_amount(value: str) -> Optional[int]:
    """'-1,234.50' / '$1,234.50 DR' / '(12.00)' / '12.00CR' -> signed cents. Empty -> None."""
    s = (value or "").strip()
    if not s:
        return None
    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative, s = True, s[1:-1]
    upper = s.upper()
    if upper.endswith("DR"):
        negative, s = True, s[:-2]
    elif upper.endswith("CR"):
        s = s[:-2]
    s = _AMOUNT_JUNK.sub("", s)
    if s.startswith("-"):
        negative, s = not negative, s[1:]
    if s.endswith("-"):
        negative, s = not negative, s[:-1]
    if not s:
        return None
    try:
        cents = int((Decimal(s) * 100).quantize(Decimal("1")))
    except InvalidOperation:
        raise ValueError(f"not a number: {value!r}")
    return -cents if negative else cents


def parse_date(value: str, fmt: str) -> date:
    return datetime.strptime(value.strip(), fmt).date()


def _looks_like_date(value: str) -> bool:
    return any(_try_date(value, f) for f in DATE_FORMATS)


def _try_date(value: str, fmt: str) -> bool:
    try:
        datetime.strptime(value.strip(), fmt)
        return True
    except ValueError:
        return False


def _is_amount(value: str) -> bool:
    try:
        return parse_amount(value) is not None
    except ValueError:
        return False


def detect_date_format(values: Sequence[str]) -> str:
    values = [v for v in values if v.strip()]
    for fmt in DATE_FORMATS:
        if values and all(_try_date(v, fmt) for v in values):
            return fmt
    # fall back to the format that parses the most values
    best = max(DATE_FORMATS, key=lambda f: sum(_try_date(v, f) for v in values))
    return best


def detect_mapping(rows: List[List[str]]) -> Mapping:
    first = rows[0]
    has_header = not any(_looks_like_date(c) for c in first) and not any(
        _is_amount(c) and c.strip() not in ("",) for c in first
    )
    m = Mapping(has_header=has_header)
    body = rows[1:] if has_header else rows
    width = max(len(r) for r in rows)
    sample = body[:200]

    if has_header:
        headers = [h.strip().lower() for h in first]
        for role in ROLES:
            for idx, h in enumerate(headers):
                if h in HEADER_ALIASES[role] and idx not in _used(m):
                    setattr(m, role, idx)
                    break
        # credit/debit beats a generic "amount" only when both exist
        if m.credit is not None and m.debit is not None:
            m.amount = None

    def column(idx: int) -> List[str]:
        return [r[idx] if idx < len(r) else "" for r in sample]

    # content-based fallback for anything still missing
    if m.date is None:
        for idx in range(width):
            vals = [v for v in column(idx) if v]
            if vals and sum(_looks_like_date(v) for v in vals) >= 0.9 * len(vals):
                m.date = idx
                break
    if m.amount is None and (m.credit is None or m.debit is None):
        numeric = []
        for idx in range(width):
            if idx in _used(m):
                continue
            vals = [v for v in column(idx) if v]
            if vals and all(_is_amount(v) for v in vals):
                numeric.append(idx)
        if numeric:
            m.amount, m.credit, m.debit = numeric[0], None, None
            if m.balance is None and len(numeric) > 1:
                m.balance = numeric[1]
    if m.description is None:
        best, best_len = None, -1
        for idx in range(width):
            if idx in _used(m):
                continue
            vals = column(idx)
            avg = sum(len(v) for v in vals) / max(1, len(vals))
            if avg > best_len:
                best, best_len = idx, avg
        m.description = best
    if m.date is not None:
        m.date_format = detect_date_format(column(m.date))
    return m


def _used(m: Mapping) -> set:
    return {v for v in (m.date, m.description, m.amount, m.credit, m.debit, m.balance) if v is not None}


def mapping_problems(m: Mapping) -> List[str]:
    problems = []
    if m.date is None:
        problems.append("Choose which column holds the date.")
    if m.description is None:
        problems.append("Choose which column holds the description.")
    if m.amount is None and m.credit is None and m.debit is None:
        problems.append("Choose an Amount column, or Credit and/or Debit columns.")
    return problems


def parse(rows: List[List[str]], m: Mapping) -> ParseResult:
    result = ParseResult()
    if mapping_problems(m):
        return result
    body = rows[1:] if m.has_header else rows
    offset = 2 if m.has_header else 1

    def cell(row: List[str], idx: Optional[int]) -> str:
        return row[idx] if idx is not None and idx < len(row) else ""

    for i, row in enumerate(body):
        line_no = i + offset
        try:
            d = parse_date(cell(row, m.date), m.date_format)
        except ValueError:
            result.errors.append((line_no, f"Unrecognised date {cell(row, m.date)!r}"))
            continue
        try:
            if m.amount is not None:
                amount = parse_amount(cell(row, m.amount))
            else:
                credit = parse_amount(cell(row, m.credit))
                debit = parse_amount(cell(row, m.debit))
                if credit is None and debit is None:
                    amount = None
                else:
                    # works whether the bank shows debits as negative or positive numbers
                    amount = abs(credit or 0) - abs(debit or 0)
            balance = parse_amount(cell(row, m.balance)) if m.balance is not None else None
        except ValueError as exc:
            result.errors.append((line_no, str(exc)))
            continue
        if amount is None:
            result.errors.append((line_no, "No amount"))
            continue
        if m.invert:
            amount = -amount
        desc = " ".join(cell(row, m.description).split()) or "(no description)"
        result.rows.append(ParsedRow(line_no, d, desc, amount, balance))

    _order_chronologically(result)
    _fingerprint(result.rows)
    for r in result.rows:
        r.merchant, r.merchant_key = clean_merchant(r.description)
    return result


def _order_chronologically(result: ParseResult) -> None:
    rows = result.rows
    if len(rows) < 2:
        result.order = "oldest_first"
        for i, r in enumerate(rows):
            r.seq = i
        return
    newest_votes = oldest_votes = 0
    for a, b in zip(rows, rows[1:]):
        if a.balance_cents is not None and b.balance_cents is not None:
            if a.balance_cents == b.balance_cents + a.amount_cents:
                newest_votes += 1
            if b.balance_cents == a.balance_cents + b.amount_cents:
                oldest_votes += 1
    if newest_votes == oldest_votes:  # no balances (or inconclusive) - use dates
        newest_votes = int(rows[0].date > rows[-1].date)
        oldest_votes = int(rows[0].date < rows[-1].date)
    newest_first = newest_votes > oldest_votes
    result.order = "newest_first" if newest_first else "oldest_first"
    ordered = list(reversed(rows)) if newest_first else list(rows)
    ordered.sort(key=lambda r: r.date)  # stable: keeps intra-day order
    for i, r in enumerate(ordered):
        r.seq = i
    result.rows = ordered


def _fingerprint(rows: List[ParsedRow]) -> None:
    seen: Counter = Counter()
    for r in rows:
        base = f"{r.date.isoformat()}|{r.amount_cents}|{r.balance_cents}|{' '.join(r.description.upper().split())}"
        seen[base] += 1
        r.fingerprint = hashlib.sha1(f"{base}#{seen[base]}".encode()).hexdigest()


# --- database -------------------------------------------------------------------

def existing_fingerprints(conn: sqlite3.Connection, account_id: Optional[int]) -> set:
    if account_id is None:
        return set()
    return {r[0] for r in conn.execute("SELECT fingerprint FROM transactions WHERE account_id = ?", (account_id,))}


@dataclass
class ImportSummary:
    import_id: int
    total: int
    added: int
    duplicates: int
    uncategorised: int


def save(conn: sqlite3.Connection, account_id: int, result: ParseResult, filename: str = "") -> ImportSummary:
    cur = conn.execute(
        "INSERT INTO imports(account_id, filename, rows_total) VALUES (?, ?, ?)",
        (account_id, filename, len(result.rows)),
    )
    import_id = cur.lastrowid
    engine = Categoriser(conn)
    added = uncategorised = 0
    for r in result.rows:
        cat, source, rule_id = engine.categorise(r.description, r.merchant, r.merchant_key, r.amount_cents)
        cur = conn.execute(
            "INSERT OR IGNORE INTO transactions(account_id, import_id, date, seq, description, merchant, "
            "merchant_key, amount_cents, balance_cents, category_id, category_source, rule_id, fingerprint) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (account_id, import_id, r.date.isoformat(), r.seq, r.description, r.merchant, r.merchant_key,
             r.amount_cents, r.balance_cents, cat, source, rule_id, r.fingerprint),
        )
        if cur.rowcount:
            added += 1
            uncategorised += cat is None
    duplicates = len(result.rows) - added
    conn.execute("UPDATE imports SET rows_added = ?, rows_duplicate = ? WHERE id = ?", (added, duplicates, import_id))
    if added == 0:
        conn.execute("DELETE FROM imports WHERE id = ?", (import_id,))
    return ImportSummary(import_id, len(result.rows), added, duplicates, uncategorised)


def import_file(conn: sqlite3.Connection, account_id: int, data: bytes, filename: str = "",
                mapping: Optional[Mapping] = None) -> ImportSummary:
    rows = read_rows(decode(data))
    m = mapping or detect_mapping(rows)
    problems = mapping_problems(m)
    if problems:
        raise ImportError_(" ".join(problems))
    result = parse(rows, m)
    if not result.rows:
        raise ImportError_("No transactions could be read from the file.")
    summary = save(conn, account_id, result, filename)
    conn.commit()
    return summary
