"""Merchant extraction and the categorisation engine.

Order of precedence when picking a category for a transaction:

1. Manual choice (category_source = 'manual') - never overwritten automatically.
2. Rules with priority >= 50 (your own rules default to 100).
3. "Learned": the category you most often chose manually for the same merchant.
4. Rules with priority < 50 (the built-in rules).
"""
from __future__ import annotations

import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

LEARNED_PRIORITY = 50

# Payment-processor prefixes that hide the real merchant name ("SQ *CIBI" -> "CIBI").
_PREFIX = re.compile(
    r"^(?:SQ ?\*|ZLR\*|KPAY\*|PAYPAL ?\*|PP\*|DBS\*|TST\* ?|IZ ?\*|SMP\*|EZI\*|CKO\*|PY ?\*|"
    r"GLOBAL-E\* ?|LS (?=\S)|SP (?=\S)|SUMUP ?\*|WWW\.)",
    re.IGNORECASE,
)
# Trailing bank boilerplate that some banks append to descriptions.
_BOILERPLATE = re.compile(
    r"\s+(?:card\s+\S*x{2,}\S*|value date\b|receipt\b|ref(?:erence)?\b|eftpos\b|visa purchase\b).*$",
    re.IGNORECASE,
)
_COMPANY_SUFFIX = re.compile(r"\b(?:PTY\.?\s*LTD\.?|PTY|LTD|P/L|INC|LLC)\b\.?", re.IGNORECASE)
_DOMAIN_TOKEN = re.compile(r"^[\w.-]+\.(?:com|net|org|io)(?:\.au)?$", re.IGNORECASE)


def clean_merchant(description: str) -> Tuple[str, str]:
    """Return (display_name, match_key) for a raw bank description."""
    raw = " ".join((description or "").split())
    text = raw.split(" - ")[0] if " - " in raw else raw
    text = _BOILERPLATE.sub("", text)
    text = text.split("\\")[0]
    text = _COMPANY_SUFFIX.sub(" ", text)
    for _ in range(3):  # "PAYPAL *SQ *X" style stacks
        stripped = _PREFIX.sub("", text, count=1)
        if stripped == text:
            break
        text = stripped
    head, sep, _tail = text.partition("/")
    if sep and len(head.strip()) >= 3:
        text = head
    tokens: List[str] = []
    for tok in text.split():
        digits = sum(ch.isdigit() for ch in tok)
        if digits >= 3:
            if "*" in tok and not tok.startswith("*"):
                tokens.append(tok.split("*")[0] + "*")
            continue
        tokens.append(tok)
    if len(tokens) > 1:  # drop trailing web addresses ("UBER *EATS HELP.UBER.COM"), keep a leading one
        tokens = tokens[:1] + [t for t in tokens[1:] if not _DOMAIN_TOKEN.match(t)]
    display = " ".join(tokens).strip(" *-.,")
    if not display:
        display = raw[:40].strip() or "Unknown"
    key = re.sub(r"[^A-Z0-9]+", " ", display.upper()).strip() or display.upper()
    return display, key


@dataclass
class Rule:
    id: int
    pattern: str
    match_type: str
    field: str
    direction: str
    category_id: int
    priority: int
    _regex: Optional[re.Pattern] = None

    def __post_init__(self) -> None:
        if self.match_type == "regex":
            self._regex = re.compile(self.pattern, re.IGNORECASE)

    def matches(self, description: str, merchant: str, amount_cents: int) -> bool:
        if self.direction == "debit" and amount_cents >= 0:
            return False
        if self.direction == "credit" and amount_cents <= 0:
            return False
        text = merchant if self.field == "merchant" else description
        if self.match_type == "regex":
            assert self._regex is not None
            return bool(self._regex.search(text))
        haystack, needle = text.lower(), self.pattern.lower().strip()
        if not needle:
            return False
        if self.match_type == "contains":
            return needle in haystack
        if self.match_type == "starts_with":
            return haystack.startswith(needle)
        if self.match_type == "exact":
            return haystack.strip() == needle
        return False


def validate_rule(pattern: str, match_type: str) -> Optional[str]:
    """Return an error message, or None if the rule is usable."""
    if not pattern.strip():
        return "Pattern can't be empty."
    if match_type == "regex":
        try:
            re.compile(pattern)
        except re.error as exc:
            return f"Invalid regular expression: {exc}"
    return None


def load_rules(conn: sqlite3.Connection) -> List[Rule]:
    rules = []
    for r in conn.execute(
        "SELECT id, pattern, match_type, field, direction, category_id, priority "
        "FROM rules ORDER BY priority DESC, is_builtin ASC, id ASC"
    ):
        try:
            rules.append(Rule(**dict(r)))
        except re.error:
            continue  # a broken regex shouldn't take the whole engine down
    return rules


def load_learned(conn: sqlite3.Connection) -> Dict[str, int]:
    """merchant_key -> the category most often chosen manually for that merchant."""
    counts: Dict[str, Counter] = defaultdict(Counter)
    latest: Dict[Tuple[str, int], int] = {}
    for r in conn.execute(
        "SELECT merchant_key, category_id, id FROM transactions "
        "WHERE category_source = 'manual' AND category_id IS NOT NULL"
    ):
        counts[r["merchant_key"]][r["category_id"]] += 1
        latest[(r["merchant_key"], r["category_id"])] = max(
            latest.get((r["merchant_key"], r["category_id"]), 0), r["id"]
        )
    learned = {}
    for key, counter in counts.items():
        # most frequent; ties broken by the most recently categorised
        learned[key] = max(counter, key=lambda cid: (counter[cid], latest[(key, cid)]))
    return learned


Result = Tuple[Optional[int], Optional[str], Optional[int]]  # (category_id, source, rule_id)


class Categoriser:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.rules = load_rules(conn)
        self.learned = load_learned(conn)

    def categorise(self, description: str, merchant: str, merchant_key: str, amount_cents: int) -> Result:
        for rule in self.rules:
            if rule.priority < LEARNED_PRIORITY:
                break
            if rule.matches(description, merchant, amount_cents):
                return rule.category_id, "rule", rule.id
        if merchant_key in self.learned:
            return self.learned[merchant_key], "learned", None
        for rule in self.rules:
            if rule.priority >= LEARNED_PRIORITY:
                continue
            if rule.matches(description, merchant, amount_cents):
                return rule.category_id, "rule", rule.id
        return None, None, None


def recategorise(
    conn: sqlite3.Connection,
    *,
    ids: Optional[Sequence[int]] = None,
    merchant_keys: Optional[Iterable[str]] = None,
) -> int:
    """Re-run automatic categorisation on non-manual transactions. Returns rows changed.

    With no filter every non-manual transaction is re-evaluated.
    """
    where = ["(category_source IS NULL OR category_source != 'manual')"]
    params: List = []
    if ids is not None:
        ids = list(ids)
        if not ids:
            return 0
        where.append(f"id IN ({','.join('?' * len(ids))})")
        params.extend(ids)
    if merchant_keys is not None:
        keys = list(set(merchant_keys))
        if not keys:
            return 0
        where.append(f"merchant_key IN ({','.join('?' * len(keys))})")
        params.extend(keys)
    engine = Categoriser(conn)
    changed = 0
    rows = conn.execute(
        "SELECT id, description, merchant, merchant_key, amount_cents, category_id, category_source, rule_id "
        f"FROM transactions WHERE {' AND '.join(where)}",
        params,
    ).fetchall()
    for r in rows:
        cat, source, rule_id = engine.categorise(r["description"], r["merchant"], r["merchant_key"], r["amount_cents"])
        if (cat, source, rule_id) != (r["category_id"], r["category_source"], r["rule_id"]):
            conn.execute(
                "UPDATE transactions SET category_id = ?, category_source = ?, rule_id = ? WHERE id = ?",
                (cat, source, rule_id, r["id"]),
            )
            changed += 1
    return changed


def set_manual_category(conn: sqlite3.Connection, txn_ids: Sequence[int], category_id: Optional[int]) -> int:
    """Manually categorise transactions, then let other transactions from the same merchants learn from it.

    Passing category_id=None hands the transactions back to automatic categorisation.
    Returns the number of *other* transactions whose category changed as a result.
    """
    txn_ids = list(txn_ids)
    if not txn_ids:
        return 0
    marks = ",".join("?" * len(txn_ids))
    keys = [r["merchant_key"] for r in conn.execute(
        f"SELECT DISTINCT merchant_key FROM transactions WHERE id IN ({marks})", txn_ids)]
    if category_id is None:
        conn.execute(
            f"UPDATE transactions SET category_id = NULL, category_source = NULL, rule_id = NULL WHERE id IN ({marks})",
            txn_ids,
        )
    else:
        conn.execute(
            f"UPDATE transactions SET category_id = ?, category_source = 'manual', rule_id = NULL WHERE id IN ({marks})",
            [category_id, *txn_ids],
        )
    # Re-evaluate everything from the same merchants (including the reset ones).
    before = {r["id"]: r["category_id"] for r in conn.execute(
        f"SELECT id, category_id FROM transactions WHERE merchant_key IN ({','.join('?' * len(keys))}) "
        f"AND id NOT IN ({marks})", [*keys, *txn_ids])}
    recategorise(conn, merchant_keys=keys)
    after = {r["id"]: r["category_id"] for r in conn.execute(
        f"SELECT id, category_id FROM transactions WHERE id IN ({','.join('?' * len(before))})", list(before))} if before else {}
    return sum(1 for i, c in before.items() if after.get(i) != c)
