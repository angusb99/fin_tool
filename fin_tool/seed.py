"""Default categories and built-in categorisation rules (tuned for Australian banks/merchants).

Built-in rules have low priority (10-20) so that anything you create yourself (priority 100)
and anything learned from your manual categorisations (priority 50) wins.
Every built-in rule can be edited or deleted on the Categories & rules page.
"""
from __future__ import annotations

import sqlite3

CATEGORIES = [
    # (name, kind)
    ("Groceries", "expense"),
    ("Dining & Takeaway", "expense"),
    ("Bars & Pubs", "expense"),
    ("Alcohol", "expense"),
    ("Transport", "expense"),
    ("Travel", "expense"),
    ("Rent & Housing", "expense"),
    ("Utilities", "expense"),
    ("Phone & Internet", "expense"),
    ("Subscriptions", "expense"),
    ("Health & Medical", "expense"),
    ("Fitness", "expense"),
    ("Insurance", "expense"),
    ("Shopping", "expense"),
    ("Entertainment", "expense"),
    ("Education", "expense"),
    ("Personal Care", "expense"),
    ("Gifts & Donations", "expense"),
    ("Fees & Interest", "expense"),
    ("Cash", "expense"),
    ("Other", "expense"),
    ("Salary", "income"),
    ("Interest", "income"),
    ("Refunds & Cashback", "income"),
    ("Other Income", "income"),
    ("Transfers", "transfer"),
    ("Credit Card Payments", "transfer"),
    ("Savings & Investments", "transfer"),
]

# (pattern, match_type, category, direction, priority, field)
# "merchant" rules look only at the cleaned merchant name, so bank boilerplate such as
# "In INTERNET" or a suburb name can't cause false matches; "description" rules are about
# the transaction type (salary, transfers, fees) which banks put after the merchant.
R = "regex"
C = "contains"
RULES = [
    # --- specific / direction-sensitive first (priority 20) ---
    ("cashback", C, "Refunds & Cashback", "credit", 20, "description"),
    (r"\b(refund|reversal)\b", R, "Refunds & Cashback", "credit", 20, "description"),
    ("salary", C, "Salary", "credit", 20, "description"),
    (r"\b(payroll|wages)\b", R, "Salary", "credit", 20, "description"),
    (r"\binterest\b", R, "Interest", "credit", 20, "description"),
    (r"\binterest\b", R, "Fees & Interest", "debit", 20, "description"),
    (r"\b(atm owner fee|fees?|overdrawn|dishonou?r)\b", R, "Fees & Interest", "debit", 20, "description"),
    (r"\batm\b.*\b(withdrawal|cash)\b|\bcash ?out\b", R, "Cash", "debit", 20, "description"),
    ("internal transfer", C, "Transfers", "any", 20, "description"),
    (r"\btransfer (to|from) (savings|offset)\b", R, "Transfers", "any", 20, "description"),
    (r"credit card|nab cards|cc bill|card repayment", R, "Credit Card Payments", "debit", 20, "description"),
    (r"\b(vanguard|commsec|stake|pearler|spaceship|raiz|selfwealth|superhero)\b", R, "Savings & Investments", "debit", 20, "merchant"),
    (r"uber \*?eats|ubereats|menulog|doordash|deliveroo", R, "Dining & Takeaway", "debit", 20, "merchant"),
    (r"uber \*?trip|\buber\b|didi|\bola\b|13cabs|taxi", R, "Transport", "debit", 15, "merchant"),
    (r"apple\.com|itunes", R, "Subscriptions", "any", 20, "merchant"),
    # --- generic (priority 10) ---
    (r"woolworths|\bcoles\b|\baldi\b|\biga\b|harris farm|foodworks|costco|grocer|\bgroc\b|fruit ?market|butcher", R, "Groceries", "any", 10, "merchant"),
    (r"myki|\bopal\b|translink|\bptv\b|citylink|linkt|eastlink|parking|\bbp\b|caltex|ampol|\bshell\b|7-eleven fuel|united petrol|neuron|lime\*|beam mobility", R, "Transport", "any", 10, "merchant"),
    (r"jetstar|qantas|virgin aus|rex airlines|airbnb|booking\.com|expedia|hotels\.com|agoda|evisa|flight centre|webjet|airasia|singapore air", R, "Travel", "any", 10, "merchant"),
    (r"\brent\b|real estate|strata|council rates|\brates\b", R, "Rent & Housing", "debit", 10, "merchant"),
    (r"energy|electricity|water bill|\bagl\b|origin energy|red energy|alinta|powershop|\bgas\b|yarra valley water|sydney water|south east water|utility", R, "Utilities", "debit", 10, "merchant"),
    (r"optus|telstra|vodafone|aussie broadband|\btpg\b|iinet|belong|superloop|amaysim|boost mobile|internet|\bnbn\b", R, "Phone & Internet", "debit", 10, "merchant"),
    (r"netflix|spotify|\bstan\b|disney|binge|hubbl|kayo|youtube|amznprime|prime vide|audible|nordvpn|microsoft|dropbox|adobe|openai|chatgpt|anthropic|claude\.ai|patreon|icloud|google \*|foxtel|paramount", R, "Subscriptions", "any", 10, "merchant"),
    (r"cinema|\bkino\b|hoyts|tickets?\b|ticketek|ticketmaster|moshtix|oztix|steam|playstation|nintendo|xbox|battle ?net|square-enix|epic games|museum|gallery|bowling|mini golf|mahjong", R, "Entertainment", "any", 10, "merchant"),
    (r"amazon|amzn mktp|ebay|kmart|\btarget\b|big w|jb hi-?fi|officeworks|bunnings|ikea|uniqlo|muji|myer|david jones|cotton on|rebel sport|the iconic|whsmith|apple store|harvey norman|\bh ?& ?m\b|\bzara\b|shoe", R, "Shopping", "any", 10, "merchant"),
    (r"chemist|pharmacy|priceline|medical|doctor|dental|dentist|physio|pathology|optometr|hospital|medicare|clinic", R, "Health & Medical", "any", 10, "merchant"),
    (r"anytime fitness|fitness|\bgym\b|f45|crossfit|yoga|pilates|climbing|aquatic|leisure centre", R, "Fitness", "any", 10, "merchant"),
    (r"\bahm\b|medibank|bupa|\bhcf\b|\bnib\b|insurance|\baami\b|budget direct|allianz|racv|nrma|\braa\b|youi|\bgio\b|\bqbe\b", R, "Insurance", "debit", 10, "merchant"),
    (r"udemy|coursera|university|\btafe\b|skillshare|domestika|textbook", R, "Education", "any", 10, "merchant"),
    (r"hairdress|barber|salon|beauty|massage|\bnails?\b|\bspa\b", R, "Personal Care", "any", 10, "merchant"),
    (r"donation|charity|gofundme|red cross|unicef|oxfam|salvation army", R, "Gifts & Donations", "debit", 10, "merchant"),
    (r"liquor|\bbws\b|dan murphy|first choice|vintage cellars|cellars|wine|bottle ?shop|brewing|brewery|distill", R, "Alcohol", "debit", 10, "merchant"),
    (r"\bhotel\b|\bbar\b|\bpub\b|tavern|social club|bowls club|\binn\b|beer ?hall|cocktail", R, "Bars & Pubs", "debit", 10, "merchant"),
    (r"cafe|caffe|coffee|espresso|bakery|bakeshop|patisserie|viennoiserie|pizza|sushi|ramen|restaurant|dining|banh mi|kitchen|noodle|dumpling|burger|mcdonald|\bkfc\b|hungry jack|domino|guzman|grill'?d|subway|gelato|juice|kebab|bistro|eatery|diner|brunetti|lamington|cannoli|chocolate|berries|bagel|donut", R, "Dining & Takeaway", "debit", 10, "merchant"),
]


def seed_defaults(conn: sqlite3.Connection) -> None:
    for name, kind in CATEGORIES:
        conn.execute("INSERT OR IGNORE INTO categories(name, kind) VALUES (?, ?)", (name, kind))
    ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM categories")}
    for pattern, match_type, category, direction, priority, field in RULES:
        conn.execute(
            "INSERT INTO rules(pattern, match_type, field, direction, category_id, priority, is_builtin) "
            "VALUES (?, ?, ?, ?, ?, ?, 1)",
            (pattern, match_type, field, direction, ids[category], priority),
        )
