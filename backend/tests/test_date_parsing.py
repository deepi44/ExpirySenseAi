"""Date parsing: 2-digit years, OCR digit substitutions and ambiguity flags."""
from __future__ import annotations

from backend.services.date_validation import normalize_ocr_digits, parse_date_from_text


def _values(text: str) -> set[str]:
    return {p.value.isoformat() for p in parse_date_from_text(text) if p.value}


def test_two_digit_year_is_parsed_and_flagged():
    parsed = parse_date_from_text("EXP 07/12/26")
    assert parsed, "two-digit year should parse"
    first = parsed[0]
    assert first.value.isoformat() == "2026-12-07"
    assert first.ambiguous is True
    assert "century" in first.note.lower()


def test_ocr_letters_repaired_only_as_fallback():
    assert _values("EXP 2O/12/2O27") == {"2027-12-20"}
    normalized, changed = normalize_ocr_digits("EXP 2O/12/2O27")
    assert changed is True
    assert normalized == "EXP 20/12/2027"
    # Plain words must never be rewritten.
    assert normalize_ocr_digits("CLASS")[1] is False


def test_genuine_four_digit_date_does_not_spawn_short_year_candidate():
    values = _values("12/12/2025")
    assert "2025-12-12" in values
    assert "2012-12-01" not in values


def test_month_short_year_is_month_precision():
    parsed = parse_date_from_text("BEST BEFORE 12/25")
    assert parsed
    item = parsed[0]
    assert item.value.isoformat() == "2025-12-01"
    assert item.precision == "month"
    assert item.ambiguous is True
