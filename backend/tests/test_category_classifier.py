"""Category classification must be honest, canonical and evidence-based."""
from __future__ import annotations

import pytest

from backend.services.category_classifier import (
    CANONICAL_CATEGORIES,
    classify_category,
    normalize_category,
)
from backend.services.ocr_service import OcrLine


def _line(text: str, confidence: float = 0.92) -> OcrLine:
    return OcrLine(text, confidence, "clahe", 0)


@pytest.mark.parametrize("text, expected", [
    ("Paracetamol Tablets 500 mg", "Medicine"),
    ("Amoxicillin 250 mg Capsules", "Medicine"),
    ("Cough Syrup for dry cough", "Medicine"),
    ("Each tablet contains Paracetamol IP 500 mg", "Medicine"),
    ("Fresh Milk 1 L", "Food"),
    ("Whole Wheat Bread", "Food"),
    ("Nutrition Facts Serving Size 30 g", "Food"),
    ("Anti-Dandruff Shampoo", "Cosmetics"),
    ("Moisturizer Face Cream", "Cosmetics"),
    ("Sunscreen SPF 50 PA++", "Cosmetics"),
    ("Laundry Detergent Powder", "Other"),
    ("Dishwash Liquid Gel", "Other"),
    ("Baby Diapers Pack", "Other"),
])
def test_canonical_categories_from_distinct_anchors(text, expected):
    result = classify_category([_line(text)])
    assert result.category == expected, text
    assert result.needs_confirmation is False, text
    assert result.source == "ocr_keyword"
    assert set(result.scores) == set(CANONICAL_CATEGORIES)


def test_cosmetics_is_the_canonical_name():
    result = classify_category([_line("Moisturiser Lotion")])
    assert result.category == "Cosmetics"
    assert "Cosmetic" not in result.scores


def test_vitamin_without_a_dosage_form_is_not_medicine():
    result = classify_category([_line("Vitamin C Gummies")])
    assert result.category == "Other"
    assert result.needs_confirmation is True


def test_vitamin_with_dosage_form_is_medicine():
    result = classify_category([_line("Vitamin D Capsules")])
    assert result.category == "Medicine"
    assert result.needs_confirmation is False


def test_vitamin_serum_is_cosmetics_not_medicine():
    result = classify_category([_line("Vitamin C Face Serum")])
    assert result.category == "Cosmetics"
    assert result.needs_confirmation is False


def test_conflicting_strong_evidence_requires_confirmation():
    result = classify_category([_line("Milk shampoo")])
    assert result.category in {"Food", "Cosmetics"}
    assert result.source == "ambiguous"
    assert result.needs_confirmation is True


def test_weak_single_word_defaults_without_guessing_food():
    for text in ("Organic", "Natural", "Household"):
        result = classify_category([_line(text, confidence=0.9)])
        assert result.category == "Other", text
        assert result.category != "Food", text
        assert result.needs_confirmation is True
        assert result.source == "default"
        assert result.confidence == 0.0


def test_low_confidence_anchor_is_not_accepted_silently():
    weak = classify_category([_line("Milk", confidence=0.2)])
    assert weak.category == "Other" and weak.source == "default"
    assert weak.needs_confirmation is True

    adequate = classify_category([_line("Milk", confidence=0.9)])
    assert adequate.category == "Food"
    assert adequate.needs_confirmation is False


def test_no_ocr_text_is_not_classified_as_food():
    result = classify_category([])
    assert result.category == "Other"
    assert result.needs_confirmation is True
    assert result.source == "default"


def test_support_only_evidence_requires_confirmation():
    result = classify_category([_line("Aloe vera and glycerin")])
    assert result.category == "Cosmetics"
    assert result.needs_confirmation is True
    assert result.source == "ambiguous"
    assert result.confidence <= 0.5


def test_legacy_names_are_read_mapped_to_canonical_categories():
    assert normalize_category("Cosmetic") == "Cosmetics"
    assert normalize_category("Personal Care") == "Cosmetics"
    assert normalize_category("Cosmetics") == "Cosmetics"
    assert normalize_category("Baby Products") == "Other"
    assert normalize_category("Household") == "Other"
    assert normalize_category("Medicine") == "Medicine"
    assert normalize_category("not-a-category") == "Other"


def test_default_category_is_normalised_and_never_food_by_accident():
    result = classify_category([_line("Organic")], default_category="Cosmetic")
    assert result.category == "Cosmetics"
    assert result.source == "default"
    assert result.needs_confirmation is True
