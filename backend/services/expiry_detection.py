"""Stage 4/5 — classify date roles from keywords+geometry; derive expiry from shelf life."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from .date_validation import ParsedDate, clamp_expiry

# keyword -> (role, weight). Order matters for overlapping matches (longest first).
ROLE_KEYWORDS: list[tuple[str, str, float]] = [
    ("best before end of", "expiry", 1.0),
    ("best before", "best_before", 0.95),
    ("expiry date", "expiry", 1.0),
    ("expires on", "expiry", 1.0),
    ("exp date", "expiry", 1.0),
    ("expiry", "expiry", 1.0),
    ("expires", "expiry", 0.98),
    ("use by", "expiry", 0.95),
    ("exp", "expiry", 0.75),
    ("manufactured on", "mfg", 1.0),
    ("manufacturing date", "mfg", 1.0),
    ("mfg date", "mfg", 1.0),
    ("date of manufacture", "mfg", 1.0),
    ("mfd", "mfg", 0.9),
    ("mfg", "mfg", 0.9),
    ("packed on", "packed_on", 0.95),
    ("packing date", "packed_on", 0.9),
    ("packed", "packed_on", 0.7),
    ("pkd", "packed_on", 0.7),
    ("shelf life", "shelf_life", 0.95),
    ("use within", "shelf_life", 0.9),
    ("validity", "shelf_life", 0.7),
]

SHELF_LIFE_RE = re.compile(
    r"(?:shelf\s*life|use\s*within|validity)?\D{0,20}(\d{1,3})\s*"
    r"(months?|mos?\.?|mth|years?|yrs?\.?|days?|weeks?)",
    re.IGNORECASE,
)


@dataclass
class RoleHit:
    role: str
    weight: float
    keyword: str
    char_pos: int


@dataclass
class ClassifiedDate:
    parsed: ParsedDate
    role: str
    role_confidence: float
    keyword: str
    distance: float            # 0..1 proximity score (1 = adjacent)
    reason: str
    raw_context: str = ""
    evidence: dict = field(default_factory=dict)


def find_role_keywords(text: str) -> list[RoleHit]:
    """Locate all role keywords in a text (lowercased compare)."""
    low = text.lower()
    hits: list[RoleHit] = []
    taken = [False] * len(low)
    # Longest keyword first so 'best before' beats 'before'-style fragments.
    for kw, role, weight in sorted(ROLE_KEYWORDS, key=lambda x: -len(x[0])):
        start = 0
        while True:
            pos = low.find(kw, start)
            if pos == -1:
                break
            if not any(taken[pos:pos + len(kw)]):
                for i in range(pos, pos + len(kw)):
                    taken[i] = True
                hits.append(RoleHit(role=role, weight=weight, keyword=kw, char_pos=pos))
            start = pos + 1
    hits.sort(key=lambda h: h.char_pos)
    return hits


def _proximity(text_len: int, a: int, b: int) -> float:
    """Char-distance proximity mapped to 0..1 (adjacent = 1, >80 chars = 0)."""
    if text_len <= 0:
        return 0.0
    dist = abs(a - b)
    return max(0.0, 1.0 - dist / 80.0)


def classify_dates(text: str, parsed_dates: list[ParsedDate], ocr_conf: float) -> list[ClassifiedDate]:
    """Assign a role to each parsed date using keyword proximity in the same text."""
    hits = find_role_keywords(text)
    out: list[ClassifiedDate] = []
    for pd in parsed_dates:
        if pd.value is None:
            continue
        raw = pd.raw or ""
        idx = text.lower().find(raw.lower())
        if idx == -1:
            idx = 0 if not text else len(text) // 2
        if not hits:
            out.append(ClassifiedDate(
                parsed=pd, role="unknown", role_confidence=0.15 * max(ocr_conf, 0.3),
                keyword="", distance=0.0,
                reason="Date found but no manufacturing/expiry keyword nearby.",
                raw_context=text[:120],
            ))
            continue
        best: RoleHit | None = None
        best_score = -1.0
        for h in hits:
            prox = _proximity(len(text), h.char_pos, idx)
            score = h.weight * (0.6 + 0.4 * prox)
            if score > best_score:
                best_score = score
                best = h
        assert best is not None
        prox = _proximity(len(text), best.char_pos, idx)
        conf = min(1.0, best_score * (0.6 + 0.4 * max(ocr_conf, 0.0)))
        reason = (f"Keyword '{best.keyword}' -> role '{best.role}' "
                  f"(proximity {prox:.2f}, keyword weight {best.weight:.2f}).")
        out.append(ClassifiedDate(
            parsed=pd, role=best.role, role_confidence=round(conf, 3),
            keyword=best.keyword, distance=prox, reason=reason,
            raw_context=text[max(0, idx - 40): idx + 60],
        ))
    return out


def parse_shelf_life(text: str) -> tuple[int, str, str] | None:
    """Parse an explicit shelf-life period: returns (amount, unit, matched_text) or None.
    Only explicit statements like 'shelf life 12 months' / 'use within 30 days' count."""
    low = text.lower()
    if not any(k in low for k in ("shelf life", "use within", "validity", "best before")):
        return None
    m = SHELF_LIFE_RE.search(low)
    if not m:
        return None
    amount = int(m.group(1))
    if amount <= 0 or amount > 60:
        return None
    unit_raw = m.group(2).lower()
    if unit_raw.startswith("mo") or unit_raw.startswith("mth"):
        unit = "months"
    elif unit_raw.startswith("y"):
        unit = "years"
    elif unit_raw.startswith("d"):
        unit = "days"
    elif unit_raw.startswith("w"):
        unit = "weeks"
    else:
        return None
    return amount, unit, m.group(0)


def add_period(d: date, amount: int, unit: str) -> date:
    """Add a shelf-life period to a date (month/year arithmetic clamps to month end)."""
    import calendar

    if unit == "days":
        from datetime import timedelta

        return d + timedelta(days=amount)
    if unit == "weeks":
        from datetime import timedelta

        return d + timedelta(weeks=amount)
    months = amount * 12 if unit == "years" else amount
    total = d.year * 12 + (d.month - 1) + months
    y, m0 = divmod(total, 12)
    m = m0 + 1
    day = min(d.day, calendar.monthrange(y, m)[1])
    return date(y, m, day)


def derive_expiry(mfg: date, shelf: tuple[int, str, str]) -> tuple[date, str]:
    """Derive expiry from manufacturing date + explicit shelf life. Returns (date, explanation)."""
    amount, unit, matched = shelf
    exp = add_period(mfg, amount, unit)
    explanation = (
        f"Derived expiry: manufacturing date {mfg.isoformat()} + explicit shelf life "
        f"'{matched.strip()}' = {exp.isoformat()}. "
        f"Calculation uses calendar {'months' if unit == 'months' else unit} from the "
        f"manufacturing date; day-of-month preserved where the month is long enough."
    )
    return exp, explanation


# ------------------- expiry status (frozen reference date) --------------------

STATUS_SAFE = "SAFE"
STATUS_SOON = "EXPIRING_SOON"
STATUS_EXPIRED = "EXPIRED"
STATUS_VERIFY = "VERIFICATION_REQUIRED"


def compute_status(
    expiry: date | None,
    reference_date: date,
    soon_days: int = 30,
    *,
    ambiguous: bool = False,
    trust_score: int | None = None,
    min_trust: int = 50,
) -> str:
    """Map an expiry date to a verdict using an injectable reference date.

    Conventions:
    - Month/year-only expiries were already clamped to end-of-period upstream.
    - SAFE: expiry is more than `soon_days` after the reference date.
    - EXPIRING_SOON: 0 <= (expiry - reference) <= soon_days (same-day counts as soon).
    - EXPIRED: expiry < reference.
    - VERIFICATION_REQUIRED: no expiry, ambiguous extraction, or low trust.
    """
    if expiry is None:
        return STATUS_VERIFY
    if ambiguous:
        return STATUS_VERIFY
    if trust_score is not None and trust_score < min_trust:
        return STATUS_VERIFY
    delta = (expiry - reference_date).days
    if delta < 0:
        return STATUS_EXPIRED
    if delta <= soon_days:
        return STATUS_SOON
    return STATUS_SAFE


def compute_product_status(product, reference_date: date, soon_days: int = 30) -> str:
    """Status for a saved Product.

    Dates the user typed or explicitly confirmed are trusted: the OCR trust gate
    must not keep a user-confirmed record stuck in VERIFICATION_REQUIRED.
    """
    if product.expiry_date is None:
        return STATUS_VERIFY
    confirmed = (getattr(product, "date_source", "") == "user"
                 or getattr(product, "date_role", "") == "user")
    if confirmed:
        delta = (product.expiry_date - reference_date).days
        if delta < 0:
            return STATUS_EXPIRED
        return STATUS_SOON if delta <= soon_days else STATUS_SAFE
    return compute_status(
        product.expiry_date, reference_date, soon_days,
        trust_score=getattr(product, "trust_score", None),
    )

