"""Stage 4 — date parsing & validation: formats, ambiguity, conventions."""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date

MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
MONTH_RE = "|".join(sorted((m for m in MONTHS if len(m) >= 3), key=len, reverse=True))

VALID_YEAR_MIN, VALID_YEAR_MAX = 1990, 2100


@dataclass
class ParsedDate:
    value: date | None
    precision: str                 # day | month | year
    ambiguous: bool = False
    pattern: str = ""
    raw: str = ""
    note: str = ""
    components: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "value": self.value.isoformat() if self.value else None,
            "precision": self.precision,
            "ambiguous": self.ambiguous,
            "pattern": self.pattern,
            "raw": self.raw,
            "note": self.note,
            "components": self.components,
        }


def _valid_day(y: int, m: int, d: int) -> bool:
    if not (VALID_YEAR_MIN <= y <= VALID_YEAR_MAX and 1 <= m <= 12):
        return False
    return 1 <= d <= calendar.monthrange(y, m)[1]


def _parse_full_date(text: str) -> ParsedDate | None:
    """DD/MM/YYYY, DD-MM-YYYY, DD.MM.YYYY with real ambiguity detection."""
    m = re.search(r"\b([0-3]?\d)([./\-\s])([0-1]?\d)\2((?:19|20)\d{2})\b", text)
    if not m:
        return None
    d, sep, mo, y = int(m.group(1)), m.group(2), int(m.group(3)), int(m.group(4))
    if not (1 <= mo <= 12):
        return None
    ambiguous = False
    note = ""
    if d <= 12 and mo <= 12 and d != mo and sep in "/-.":
        ambiguous = True
        note = (f"Both '{d:02d}{sep}{mo:02d}' and '{mo:02d}{sep}{d:02d}' are valid "
                f"(DD{sep}MM vs MM{sep}DD). Read as day-first (DD{sep}MM); confirmation advised.")
    if not _valid_day(y, mo, d):
        if _valid_day(y, d, mo) and sep in "/-.":
            return ParsedDate(date(y, d, mo), "day", ambiguous=True, pattern=f"MM{sep}DD{sep}YYYY",
                              raw=m.group(0),
                              note="Only the month-first reading is a valid calendar date.",
                              components={"year": y, "month": d, "day": mo})
        return None
    return ParsedDate(date(y, mo, d), "day", ambiguous=ambiguous, pattern=f"DD{sep}MM{sep}YYYY",
                      raw=m.group(0), note=note, components={"year": y, "month": mo, "day": d})


def _parse_iso_date(text: str) -> ParsedDate | None:
    m = re.search(r"\b((?:19|20)\d{2})[-./]([01]?\d)[-./]([0-3]?\d)\b", text)
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not _valid_day(y, mo, d):
        return None
    return ParsedDate(date(y, mo, d), "day", ambiguous=False, pattern="YYYY-MM-DD", raw=m.group(0),
                      components={"year": y, "month": mo, "day": d})


def _parse_month_year(text: str) -> ParsedDate | None:
    """MM/YYYY, MM-YYYY, MM.YYYY -> month precision."""
    m = re.search(r"(?<!\d[./\-])(?<!\d)([01]?\d)[./\-]((?:19|20)\d{2})(?![\d./\-])", text)
    if not m:
        return None
    mo, y = int(m.group(1)), int(m.group(2))
    if not (1 <= mo <= 12 and VALID_YEAR_MIN <= y <= VALID_YEAR_MAX):
        return None
    return ParsedDate(date(y, mo, 1), "month", ambiguous=False, pattern="MM/YYYY", raw=m.group(0),
                      components={"year": y, "month": mo})


def _parse_month_name_date(text: str) -> ParsedDate | None:
    """'12 Jan 2025', 'Jan 12, 2025', 'Jan 2025'."""
    t = text.lower()
    m = re.search(rf"\b(\d{{1,2}})\s+({MONTH_RE})\.?,?\s+((?:19|20)\d{{2}})\b", t)
    if m:
        d, mo, y = int(m.group(1)), MONTHS[m.group(2)], int(m.group(3))
        if _valid_day(y, mo, d):
            return ParsedDate(date(y, mo, d), "day", pattern="DD Month YYYY", raw=m.group(0),
                              components={"year": y, "month": mo, "day": d})
    m = re.search(rf"\b({MONTH_RE})\.?\s+(\d{{1,2}}),?\s+((?:19|20)\d{{2}})\b", t)
    if m:
        mo, d, y = MONTHS[m.group(1)], int(m.group(2)), int(m.group(3))
        if _valid_day(y, mo, d):
            return ParsedDate(date(y, mo, d), "day", pattern="Month DD, YYYY", raw=m.group(0),
                              components={"year": y, "month": mo, "day": d})
    m = re.search(rf"\b({MONTH_RE})\.?\s+((?:19|20)\d{{2}})\b", t)
    if m:
        mo, y = MONTHS[m.group(1)], int(m.group(2))
        if 1 <= mo <= 12 and VALID_YEAR_MIN <= y <= VALID_YEAR_MAX:
            return ParsedDate(date(y, mo, 1), "month", pattern="Month YYYY", raw=m.group(0),
                              components={"year": y, "month": mo})
    return None


def _parse_short_year_date(text: str) -> ParsedDate | None:
    """DD/MM/YY and MM/YY with an explicit, flagged century assumption."""
    m = re.search(r"(?<!\d[./\-])(?<!\d)([0-3]?\d)([./\-])([0-1]?\d)\2(\d{2})(?!\d)", text)
    if m:
        d, sep, mo, yy = int(m.group(1)), m.group(2), int(m.group(3)), int(m.group(4))
        y = 2000 + yy if yy <= 50 else 1900 + yy
        if 1 <= mo <= 12 and _valid_day(y, mo, d):
            ambiguous = d <= 12 and mo <= 12 and d != mo
            note = f"Two-digit year '{yy:02d}' read as {y}; century assumption needs confirmation."
            if ambiguous:
                note += f" Both DD{sep}MM and MM{sep}DD are valid; read as day-first."
            return ParsedDate(date(y, mo, d), "day", ambiguous=True,
                              pattern=f"DD{sep}MM{sep}YY", raw=m.group(0), note=note,
                              components={"year": y, "month": mo, "day": d})
    m = re.search(r"(?<!\d[./\-])(?<!\d)([01]?\d)([./\-])(\d{2})(?![\d./\-])", text)
    if m:
        mo, yy = int(m.group(1)), int(m.group(3))
        y = 2000 + yy if yy <= 50 else 1900 + yy
        if 1 <= mo <= 12 and VALID_YEAR_MIN <= y <= VALID_YEAR_MAX:
            return ParsedDate(date(y, mo, 1), "month", ambiguous=True, pattern="MM/YY",
                              raw=m.group(0),
                              note=f"Two-digit year '{yy:02d}' read as {y}; confirmation advised.",
                              components={"year": y, "month": mo})
    return None


def _parse_year_only(text: str) -> ParsedDate | None:
    m = re.search(r"\b((?:19|20)\d{2})\b", text)
    if not m:
        return None
    y = int(m.group(1))
    if not (VALID_YEAR_MIN <= y <= VALID_YEAR_MAX):
        return None
    return ParsedDate(date(y, 1, 1), "year", ambiguous=True, pattern="YYYY", raw=m.group(0),
                      note="Year-only value: low precision.", components={"year": y})


PARSERS = [
    _parse_iso_date, _parse_full_date, _parse_short_year_date,
    _parse_month_year, _parse_month_name_date,
]

# OCR frequently substitutes these letters for digits on printed date stamps.
_OCR_DIGIT_MAP = str.maketrans({
    "O": "0", "o": "0", "I": "1", "l": "1", "|": "1",
    "S": "5", "s": "5", "B": "8", "Z": "2", "z": "2",
})
_OCR_TOKEN_RE = re.compile(r"[0-9OoIl|SsBbZz]{2,}")


def normalize_ocr_digits(text: str) -> tuple[str, bool]:
    """Repair digit-like tokens such as '2O25' or 'O7/12' without touching words."""
    if not text:
        return text, False

    def repair(match: re.Match[str]) -> str:
        token = match.group(0)
        if not any(ch.isdigit() for ch in token):
            return token  # 'CLASS' etc. stay untouched
        return token.translate(_OCR_DIGIT_MAP)

    fixed = _OCR_TOKEN_RE.sub(repair, text)
    return fixed, fixed != text


def _run_parsers(text: str) -> list[ParsedDate]:
    found: list[ParsedDate] = []
    seen: set[tuple] = set()
    for parser in PARSERS:
        res = parser(text)
        if res is None or res.value is None:
            continue
        key = (res.value.isoformat(), res.precision, res.pattern)
        if key in seen:
            continue
        seen.add(key)
        found.append(res)
    if not found:
        res = _parse_year_only(text)
        if res and res.value:
            found.append(res)
    return found


def parse_date_from_text(text: str) -> list[ParsedDate]:
    """Extract ALL plausible dates found in a text (labels may carry several)."""
    found = _run_parsers(text)
    if found:
        return found

    # Only fall back to OCR error repair when the original text yielded nothing,
    # so a genuine date is never replaced by a guess.
    normalized, changed = normalize_ocr_digits(text)
    if not changed:
        return found
    repaired = _run_parsers(normalized)
    for item in repaired:
        item.note = ((item.note + " ").strip()
                     + f"OCR characters normalized from {text!r}.")
    return repaired


def clamp_expiry(parsed: object, role: str) -> tuple[date | None, str]:
    """Apply documented month/year-only conventions.

    - month-only EXPIRY -> last day of that month (usable through month end)
    - month-only MFG     -> first day of that month
    - year-only expiry   -> 31 Dec of that year; year-only mfg -> 1 Jan
    Returns (value, convention_note).
    """
    if parsed is None:
        return None, ""
    if isinstance(parsed, date):
        return parsed, ""
    if hasattr(parsed, "parsed") and getattr(parsed, "parsed") is not None:
        parsed = getattr(parsed, "parsed")
    val = getattr(parsed, "value", None) or getattr(parsed, "parsed_date", None)
    if val is None:
        return None, ""
    prec = getattr(parsed, "precision", "day")
    if prec == "month":
        last = calendar.monthrange(val.year, val.month)[1]
        if role == "mfg":
            return date(val.year, val.month, 1), "Month-only manufacturing date read as the 1st of the month."
        return (date(val.year, val.month, last),
                f"Month-only expiry read as the last day of the month ({calendar.month_name[val.month]} {val.year}).")
    if prec == "year":
        if role == "mfg":
            return date(val.year, 1, 1), "Year-only manufacturing date read as 1 Jan."
        return date(val.year, 12, 31), "Year-only expiry read as 31 Dec of that year."
    return val, ""

