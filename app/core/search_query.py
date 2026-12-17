"""Gmail-style search query parsing.

Turns a query like ``title:utah -tag:bill type:bill,invoice amount:>100 "water bill" after:2024``
into free-text (for full-text search) plus structured filter terms. Each term keeps
its character span so the UI can remove a single filter from the query.
"""

import re
from dataclasses import dataclass
from datetime import date, timedelta

# Operator aliases -> canonical key
OPERATORS = {
    "title": "title",
    "name": "title",
    "ocr": "ocr",
    "text": "ocr",
    "content": "ocr",
    "tag": "tag",
    "type": "type",
    "company": "company",
    "from": "company",
    "notes": "notes",
    "note": "notes",
    "is": "is",
    "has": "has",
    "after": "after",
    "since": "after",
    "before": "before",
    "date": "date",
    "year": "date",
    "newer_than": "newer_than",
    "older_than": "older_than",
    "amount": "amount",
    "account": "account",
    "acct": "account",
    "filename": "filename",
    "file": "filename",
    "due": "due",
    "due_before": "due_before",
    "due_after": "due_after",
    "uploaded": "uploaded",
    "uploaded_after": "uploaded_after",
    "uploaded_before": "uploaded_before",
}

IS_VALUES = {"untagged", "untyped", "unpaid", "paid", "overdue", "dismissed", "bill"}
HAS_VALUES = {"notes", "tags", "text", "type", "due", "amount", "account"}

# Operators that support comma-separated OR values when unquoted (e.g. type:bill,invoice)
MULTI_VALUE_OPERATORS = {
    "tag",
    "type",
    "company",
    "is",
    "has",
    "title",
    "ocr",
    "notes",
    "account",
    "filename",
}

# key:"quoted value" | key:value | "quoted phrase" | bare word; optional leading -
_TOKEN = re.compile(
    r'(?P<neg>-)?(?:(?P<key>[A-Za-z_]+):(?:"(?P<qval>[^"]*)"?|(?P<val>[^\s"]*))'
    r'|"(?P<phrase>[^"]*)"?|(?P<word>[^\s"]+))'
)
_DATE = re.compile(r"^(\d{4})(?:[-/](\d{1,2})(?:[-/](\d{1,2}))?)?$")
_RELATIVE = re.compile(r"^(\d{1,6})([dwmy])$")
_AMOUNT_NUM = r"\$?(\d{1,12}(?:,\d{3})*(?:\.\d{1,2})?|\d{1,12}(?:\.\d{1,2})?)"
_AMOUNT_RANGE = re.compile(rf"^{_AMOUNT_NUM}\.\.{_AMOUNT_NUM}$")
_AMOUNT_CMP = re.compile(rf"^(<=|>=|<|>)?{_AMOUNT_NUM}$")


@dataclass
class Term:
    key: str  # canonical operator key
    value: str
    negated: bool
    start: int  # span in the original query
    end: int
    quoted: bool = False


@dataclass
class ParsedQuery:
    text: str  # free text for websearch_to_tsquery ("" if none)
    terms: list[Term]
    errors: list[str]


class DateRange:
    """Half-open [start, end) range of ISO date strings."""

    def __init__(self, start: date, end: date):
        self.start = start.isoformat()
        self.end = end.isoformat()

    @property
    def start_date(self) -> date:
        return date.fromisoformat(self.start)

    @property
    def end_date(self) -> date:
        return date.fromisoformat(self.end)


@dataclass
class AmountRange:
    """Numeric bounds for ``amount:`` queries (None means unbounded)."""

    min_val: float | None = None
    min_inclusive: bool = True
    max_val: float | None = None
    max_inclusive: bool = True


def split_term_values(term: Term) -> list[str]:
    """Split unquoted comma-separated values for OR-capable operators."""
    if not term.quoted and term.key in MULTI_VALUE_OPERATORS and "," in term.value:
        parts = [v.strip() for v in term.value.split(",") if v.strip()]
        if parts:
            return parts
    return [term.value]


def parse_period(value: str, today: date | None = None) -> DateRange | None:
    """Parse ``2024``, ``2024-03``, ``2024-03-15`` (``/`` also accepted) or ``today``."""
    lowered = value.strip().lower()
    if lowered == "today":
        t = today or date.today()
        return DateRange(t, t + timedelta(days=1))
    m = _DATE.match(value)
    if not m:
        return None
    year, month, day = int(m[1]), m[2], m[3]
    try:
        if day:
            start = date(year, int(month), int(day))
            return DateRange(start, start + timedelta(days=1))
        if month:
            start = date(year, int(month), 1)
            end = date(year + (start.month == 12), start.month % 12 + 1, 1)
            return DateRange(start, end)
        return DateRange(date(year, 1, 1), date(year + 1, 1, 1))
    except (ValueError, OverflowError):  # e.g. 2024-02-30, 9999-12-31
        return None


def parse_relative(
    value: str, today: date | None = None, future: bool = False
) -> date | None:
    """``30d`` / ``2w`` / ``6m`` / ``1y`` -> date offset from today (past by default)."""
    m = _RELATIVE.match(value.lower())
    if not m:
        return None
    n, unit = int(m[1]), m[2]
    days = {"d": 1, "w": 7, "m": 30, "y": 365}[unit] * n
    try:
        base = today or date.today()
        return base + timedelta(days=days) if future else base - timedelta(days=days)
    except OverflowError:
        return None


def parse_amount(value: str) -> AmountRange | None:
    """Parse ``>100``, ``>=50``, ``<200``, ``50..200``, ``$123.45``."""
    cleaned = value.strip().replace(" ", "")
    if not cleaned:
        return None

    m = _AMOUNT_RANGE.match(cleaned)
    if m:
        low = float(m[1].replace(",", ""))
        high = float(m[2].replace(",", ""))
        if low > high:
            return None
        return AmountRange(
            min_val=low, min_inclusive=True, max_val=high, max_inclusive=True
        )

    m = _AMOUNT_CMP.match(cleaned)
    if not m:
        return None
    op, raw_num = m[1], m[2]
    num = float(raw_num.replace(",", ""))
    if op == ">":
        return AmountRange(min_val=num, min_inclusive=False)
    if op == ">=":
        return AmountRange(min_val=num, min_inclusive=True)
    if op == "<":
        return AmountRange(max_val=num, max_inclusive=False)
    if op == "<=":
        return AmountRange(max_val=num, max_inclusive=True)
    # Exact match within half a cent so floating-point / rounding stays sane
    return AmountRange(
        min_val=num - 0.005,
        min_inclusive=True,
        max_val=num + 0.005,
        max_inclusive=True,
    )


def normalize_type(value: str) -> str:
    """``Bank Statement`` / ``bank-statement`` -> ``bank_statement``."""
    return re.sub(r"[\s-]+", "_", value.strip().lower())


def _validate(key: str, value: str, quoted: bool = False) -> str | None:
    """Return an error message if the operator value is unusable."""
    if key == "is":
        vals = (
            [v.strip() for v in value.split(",") if v.strip()]
            if not quoted and "," in value
            else [value]
        )
        for v in vals:
            if v.lower() not in IS_VALUES:
                return f"is:{v} isn't supported (try {', '.join(sorted(IS_VALUES))})"
    if key == "has":
        vals = (
            [v.strip() for v in value.split(",") if v.strip()]
            if not quoted and "," in value
            else [value]
        )
        for v in vals:
            if v.lower() not in HAS_VALUES:
                return f"has:{v} isn't supported (try {', '.join(sorted(HAS_VALUES))})"
    if key in (
        "after",
        "before",
        "date",
        "uploaded",
        "uploaded_after",
        "uploaded_before",
    ):
        if not parse_period(value):
            return f"{key}:{value} isn't a date (use 2024, 2024-03 or 2024-03-15)"
    if key in ("due", "due_before", "due_after"):
        if not parse_period(value) and not parse_relative(value, future=True):
            return (
                f"{key}:{value} isn't a date or duration "
                "(use 2025-03-15, today, 7d or 30d)"
            )
    if key in ("newer_than", "older_than") and not parse_relative(value):
        return f"{key}:{value} isn't a duration (use 30d, 2w, 6m or 1y)"
    if key == "amount" and not parse_amount(value):
        return (
            f"amount:{value} isn't a valid amount " "(use >100, <50, 50..200 or 123.45)"
        )
    return None


def parse_query(q: str) -> ParsedQuery:
    text_parts: list[str] = []
    terms: list[Term] = []
    errors: list[str] = []

    for m in _TOKEN.finditer(q):
        key = m["key"]
        canonical = OPERATORS.get(key.lower()) if key else None
        if canonical:
            is_quoted = m["qval"] is not None
            value = (m["qval"] if is_quoted else m["val"] or "").strip()
            if not value:
                continue  # "tag:" with nothing after it yet — still being typed
            error = _validate(canonical, value, quoted=is_quoted)
            if error:
                if error not in errors:
                    errors.append(error)
                continue
            terms.append(
                Term(canonical, value, bool(m["neg"]), m.start(), m.end(), is_quoted)
            )
        else:
            # Free text — including unknown "foo:bar" tokens, kept verbatim
            text_parts.append(m[0])

    return ParsedQuery(" ".join(text_parts).strip(), terms, errors)
