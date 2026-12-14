from datetime import date

import pytest

from fin_tool import importer
from fin_tool.importer import Mapping, detect_mapping, parse, parse_amount, read_rows

from .conftest import fixture_bytes, make_account


@pytest.mark.parametrize("raw, cents", [
    ("12.34", 1234), ("-12.34", -1234), ("$1,234.50", 123450), ("(12.00)", -1200),
    ("12.00 DR", -1200), ("12.00CR", 1200), ("+1000.00", 100000), ("12.50-", -1250),
    ("", None), ("  ", None), ("AUD 5", 500),
])
def test_parse_amount(raw, cents):
    assert parse_amount(raw) == cents


def test_parse_amount_rejects_text():
    with pytest.raises(ValueError):
        parse_amount("abc")


def _parse(name):
    rows = read_rows(importer.decode(fixture_bytes(name)))
    m = detect_mapping(rows)
    return m, parse(rows, m)


def test_detects_credit_debit_layout():
    m, result = _parse("bank_credit_debit.csv")
    assert m.has_header and (m.date, m.description, m.credit, m.debit, m.balance) == (0, 1, 2, 3, 4)
    assert m.amount is None and m.date_format == "%d/%m/%Y"
    assert len(result.rows) == 14 and not result.errors
    assert result.order == "newest_first"
    # stored oldest-first with a chronological sequence
    assert result.rows[0].date == date(2026, 11, 1) and result.rows[0].amount_cents == -280000
    assert result.rows[-1].description.startswith("SQ *CORNER CAFE")
    assert [r.seq for r in result.rows] == list(range(14))
    salary = [r for r in result.rows if "Salary" in r.description]
    assert all(r.amount_cents == 320000 for r in salary)


def test_detects_headerless_signed_amount_layout():
    m, result = _parse("headerless_amount.csv")
    assert not m.has_header
    assert (m.date, m.amount, m.description, m.balance) == (0, 1, 2, 3)
    assert len(result.rows) == 4
    assert result.order == "oldest_first"
    # identical rows on the same day are both kept (different balances)
    aldi = [r for r in result.rows if r.merchant == "ALDI STORES"]
    assert len(aldi) == 2 and aldi[0].fingerprint != aldi[1].fingerprint
    assert result.rows[0].merchant == "NETFLIX.COM MELBOURNE AU"


def test_positive_debits_and_bad_rows():
    m, result = _parse("positive_debits.csv")
    assert m.date_format == "%Y-%m-%d" and m.debit == 2 and m.credit == 3
    amounts = [r.amount_cents for r in result.rows]
    assert amounts == [-123456, 3456]
    assert len(result.errors) == 1 and result.errors[0][0] == 4


def test_invert_flag_flips_signs():
    rows = read_rows(importer.decode(fixture_bytes("positive_debits.csv")))
    m = detect_mapping(rows)
    m.invert = True
    assert [r.amount_cents for r in parse(rows, m).rows] == [123456, -3456]


def test_mapping_from_form_round_trip():
    m = Mapping.from_form({"has_header": "1", "col_date": "0", "col_description": "2", "col_amount": "-1",
                           "col_credit": "3", "col_debit": "4", "col_balance": "-1", "date_format": "%Y-%m-%d"})
    assert (m.date, m.description, m.amount, m.credit, m.debit, m.balance) == (0, 2, None, 3, 4, None)
    assert importer.mapping_problems(m) == []
    assert importer.mapping_problems(Mapping()) != []


def test_reimport_is_deduplicated(conn):
    acct = make_account(conn)
    first = importer.import_file(conn, acct, fixture_bytes("bank_credit_debit.csv"), "a.csv")
    assert (first.added, first.duplicates) == (14, 0)
    again = importer.import_file(conn, acct, fixture_bytes("bank_credit_debit.csv"), "a.csv")
    assert (again.added, again.duplicates) == (0, 14)
    # an empty import isn't kept in the history
    assert conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 1


def test_overlapping_export_only_adds_new_rows(conn):
    acct = make_account(conn)
    lines = fixture_bytes("bank_credit_debit.csv").decode().splitlines()
    header, body = lines[0], lines[1:]
    older = "\n".join([header] + body[5:]).encode()          # Nov - early Dec
    newer = "\n".join([header] + body[:8]).encode()          # overlaps by 3 rows
    assert importer.import_file(conn, acct, older).added == 9
    s = importer.import_file(conn, acct, newer)
    assert (s.added, s.duplicates) == (5, 3)
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 14


def test_same_file_into_different_accounts_is_not_a_duplicate(conn):
    a, b = make_account(conn, "A"), make_account(conn, "B")
    assert importer.import_file(conn, a, fixture_bytes("headerless_amount.csv")).added == 4
    assert importer.import_file(conn, b, fixture_bytes("headerless_amount.csv")).added == 4


def test_empty_file_raises():
    with pytest.raises(importer.ImportError_):
        read_rows("\n\n")
