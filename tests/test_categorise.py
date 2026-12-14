import pytest

from fin_tool import importer
from fin_tool.categorise import Categoriser, clean_merchant, recategorise, set_manual_category, validate_rule

from .conftest import category_id, fixture_bytes, make_account


@pytest.mark.parametrize("description, merchant", [
    ("SQ *MELBOURNE FARMERS MAR - Visa Purchase - Receipt 132443In Carlton Nort Date 04 Dec 2026 Card 462263xxxxxx8455",
     "MELBOURNE FARMERS MAR"),
    ("WOOLWORTHS/63-93 MERCHANT - Visa Purchase - Receipt 1", "WOOLWORTHS"),
    ("COLES 0583 - Visa Purchase", "COLES"),
    ("PAYPAL *APPLE.COM/BILL - Visa Purchase", "APPLE.COM"),
    ("UBER *EATS HELP.UBER.COM - Visa Purchase", "UBER *EATS"),
    ("TWELFTH HOUR PTY LTD - Visa Purchase", "TWELFTH HOUR"),
    ("NORTHCOTE IGA      \\NORTH COTE - Visa Purchase", "NORTHCOTE IGA"),
    ("PAYPAL *SPOTIFY*P49475C - Visa Purchase", "SPOTIFY"),
    ("ZLR*Lord Newry Hotel (N - Visa Purchase", "Lord Newry Hotel (N"),
    ("WOOLWORTHS 1234 SYDNEY AU Card xx1234 Value Date: 01/01/2026", "WOOLWORTHS SYDNEY AU"),
    ("", "Unknown"),
])
def test_clean_merchant(description, merchant):
    display, key = clean_merchant(description)
    assert display == merchant
    assert key == key.upper()


def test_merchant_key_ignores_punctuation_and_case():
    assert clean_merchant("SQ *Joe's Shoe Store - x")[1] == "JOE S SHOE STORE"
    assert clean_merchant("SQ *JOE'S SHOE STORE - y")[1] == "JOE S SHOE STORE"


def test_validate_rule():
    assert validate_rule("", "contains")
    assert validate_rule("(", "regex")
    assert validate_rule("coffee", "contains") is None


def _import(conn):
    acct = make_account(conn)
    importer.import_file(conn, acct, fixture_bytes("bank_credit_debit.csv"))
    return acct


def _cat_of(conn, merchant_like):
    row = conn.execute("SELECT c.name, t.category_source FROM transactions t LEFT JOIN categories c "
                       "ON c.id = t.category_id WHERE t.merchant LIKE ?", (merchant_like,)).fetchone()
    return tuple(row)


def test_builtin_rules(conn):
    _import(conn)
    assert _cat_of(conn, "WOOLWORTHS") == ("Groceries", "rule")
    assert _cat_of(conn, "COLES") == ("Groceries", "rule")
    assert _cat_of(conn, "ACME%Salary") == ("Salary", "rule")
    assert _cat_of(conn, "Savings") == ("Transfers", "rule")
    assert _cat_of(conn, "myki%") == ("Transport", "rule")
    assert _cat_of(conn, "Tom Smith Rent") == ("Rent & Housing", "rule")
    assert _cat_of(conn, "Utility Bill Cashback") == ("Refunds & Cashback", "rule")
    assert _cat_of(conn, "CORNER CAFE") == ("Dining & Takeaway", "rule")
    assert _cat_of(conn, "MYSTERY SHOP") == (None, None)


def test_boilerplate_does_not_trigger_rules(conn):
    """'In INTERNET' in a card description must not make a game purchase a phone bill."""
    _import(conn)
    assert _cat_of(conn, "square-enix") == ("Entertainment", "rule")


def test_manual_choice_teaches_the_merchant(conn):
    _import(conn)
    ids = [r[0] for r in conn.execute("SELECT id FROM transactions WHERE merchant = 'CORNER CAFE' ORDER BY id")]
    assert len(ids) == 3
    bars = category_id(conn, "Bars & Pubs")
    changed = set_manual_category(conn, ids[:1], bars)
    assert changed == 2  # the other two follow via 'learned'
    rows = conn.execute("SELECT category_id, category_source FROM transactions WHERE merchant = 'CORNER CAFE' "
                        "ORDER BY id").fetchall()
    assert [tuple(r) for r in rows] == [(bars, "manual"), (bars, "learned"), (bars, "learned")]
    # future imports learn too
    engine = Categoriser(conn)
    display, key = clean_merchant("SQ *CORNER CAFE - Visa Purchase - new")
    assert engine.categorise("SQ *CORNER CAFE - Visa Purchase - new", display, key, -400) == (bars, "learned", None)


def test_user_rule_beats_learned_but_never_manual(conn):
    _import(conn)
    ids = [r[0] for r in conn.execute("SELECT id FROM transactions WHERE merchant = 'CORNER CAFE' ORDER BY id")]
    set_manual_category(conn, ids[:1], category_id(conn, "Bars & Pubs"))
    gifts = category_id(conn, "Gifts & Donations")
    conn.execute("INSERT INTO rules(pattern, match_type, field, direction, category_id, priority) "
                 "VALUES ('corner cafe', 'contains', 'description', 'any', ?, 100)", (gifts,))
    recategorise(conn)
    rows = conn.execute("SELECT category_id, category_source FROM transactions WHERE merchant = 'CORNER CAFE' "
                        "ORDER BY id").fetchall()
    assert rows[0]["category_source"] == "manual" and rows[0]["category_id"] != gifts
    assert all(r["category_id"] == gifts and r["category_source"] == "rule" for r in rows[1:])


def test_resetting_to_automatic(conn):
    _import(conn)
    tid = conn.execute("SELECT id FROM transactions WHERE merchant = 'WOOLWORTHS'").fetchone()[0]
    set_manual_category(conn, [tid], category_id(conn, "Shopping"))
    set_manual_category(conn, [tid], None)
    assert _cat_of(conn, "WOOLWORTHS") == ("Groceries", "rule")


def test_direction_restricted_rule(conn):
    _import(conn)
    other_income = category_id(conn, "Other Income")
    conn.execute("INSERT INTO rules(pattern, match_type, field, direction, category_id, priority) "
                 "VALUES ('rent', 'contains', 'merchant', 'credit', ?, 100)", (other_income,))
    recategorise(conn)
    assert _cat_of(conn, "Tom Smith Rent") == ("Rent & Housing", "rule")  # money out: rule doesn't apply
