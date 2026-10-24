"""Extract product name, category and batch/lot number from real OCR lines.

Everything here is derived from the OCR engine's own text and confidence values.
When a field cannot be identified reliably the extractor returns an empty value
(or the caller's default category) and an explicit zero/low confidence instead of
inventing a result.  The scores are extraction confidence only: they say nothing
about whether a product is safe to consume.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .date_validation import parse_date_from_text
from .expiry_detection import find_role_keywords
from .ocr_service import OcrLine

# Keyword -> weight. The classifier emits only the four product categories the
# workflow requires: Medicine, Cosmetic, Food and Other. Legacy category names
# (Cosmetics, Personal Care, Baby Products, Household) are still accepted by the
# API so existing saved products keep working, but new detections are normalised
# into the four primary categories.
CATEGORY_KEYWORDS: dict[str, dict[str, float]] = {
    "Food": {
        "milk": 1.0, "juice": 1.0, "yogurt": 1.0, "yoghurt": 1.0, "curd": 1.0,
        "cheese": 1.0, "butter": 1.0, "ice cream": 1.0, "bread": 1.0, "rice": 1.0,
        "flour": 1.0, "cereal": 1.0, "biscuit": 1.0, "cookie": 1.0, "chocolate": 1.0,
        "candy": 1.0, "snack": 1.0, "chips": 1.0, "tea": 0.8, "coffee": 0.8,
        "water": 0.7, "oil": 0.8, "sauce": 1.0, "ketchup": 1.0, "jam": 1.0,
        "honey": 1.0, "egg": 0.9, "meat": 1.0, "chicken": 1.0, "fish": 1.0,
        "fruit": 1.0, "vegetable": 1.0, "salt": 0.8, "sugar": 0.8, "pasta": 1.0,
        "noodle": 1.0, "soup": 1.0, "beverage": 1.0, "drink": 1.0, "soda": 1.0,
        "beer": 1.0, "wine": 1.0, "protein": 0.7, "organic": 0.5, "food": 0.9,
        "almond": 0.7, "soy": 0.7, "oat": 0.7, "wheat": 0.8, "grain": 0.8,
        "spice": 0.8, "masala": 1.0, "pickle": 1.0, "baby food": 1.0,
        "formula": 0.9, "infant formula": 1.0,
    },
    "Medicine": {
        "tablet": 1.0, "capsule": 1.0, "syrup": 1.0, "medicine": 1.0, "pharma": 1.0,
        "paracetamol": 1.0, "ibuprofen": 1.0, "aspirin": 1.0, "antibiotic": 1.0,
        "vitamin": 1.0, "supplement": 0.9, "ointment": 1.0, "drops": 0.9,
        "dosage": 0.9, "mg": 0.4, "analgesic": 1.0, "antiseptic": 0.9,
        "tablets": 1.0, "capsules": 1.0, "inhaler": 1.0,
    },
    "Cosmetic": {
        "lipstick": 1.0, "mascara": 1.0, "foundation": 1.0, "makeup": 1.0,
        "perfume": 1.0, "serum": 1.0, "sunscreen": 1.0, "moisturizer": 1.0,
        "moisturiser": 1.0, "cleanser": 1.0, "toner": 1.0, "cosmetic": 1.0,
        "eyeliner": 1.0, "blush": 1.0, "concealer": 1.0, "nail polish": 1.0,
        "skincare": 1.0, "skin care": 1.0, "face cream": 1.0, "face wash": 1.0,
        "shampoo": 1.0, "conditioner": 1.0, "soap": 1.0, "toothpaste": 1.0,
        "toothbrush": 0.9, "deodorant": 1.0, "body wash": 1.0, "hand wash": 1.0,
        "sanitizer": 1.0, "sanitiser": 1.0, "razor": 0.8, "shaving": 0.8,
        "lotion": 1.0, "wet wipes": 0.9, "baby lotion": 1.0, "baby shampoo": 1.0,
        "baby wipes": 0.8,
    },
    "Other": {
        "detergent": 1.0, "cleaner": 1.0, "dishwash": 1.0, "bleach": 1.0,
        "disinfectant": 1.0, "paper towel": 1.0, "trash bag": 1.0,
        "garbage bag": 1.0, "bulb": 0.8, "battery": 0.8, "aluminium foil": 1.0,
        "foil": 0.7, "household": 1.0, "laundry": 1.0, "fabric softener": 1.0,
        "diaper": 1.0, "nappy": 1.0, "pacifier": 1.0,
    },
}

CATEGORY_NAMES = ["Food", "Medicine", "Cosmetic", "Other"]
# Below this evidence score a keyword hit is too weak to claim a category.
CATEGORY_MIN_CONFIDENCE = 0.35

BATCH_RE = re.compile(
    r"\b(?:batch(?:\s*(?:no\.?|number|#))?|b\.?\s*no\.?|lot(?:\s*no\.?)?|code)"
    r"\s*[:#\-]?\s*([A-Z0-9][A-Z0-9\-\/]{2,24})\b",
    re.IGNORECASE,
)
# Brand is only extracted when the label explicitly names it. We never infer a
# brand from an arbitrary line, which would risk inventing unreadable data.
BRAND_RE = re.compile(
    r"\b(?:brand(?:\s*name)?|marketed\s*by|manufactured\s*by|mfd\.?\s*by|"
    r"mfg\.?\s*by|made\s*by|packed\s*by)\s*[:\-]\s*(.{2,80})",
    re.IGNORECASE,
)
DATE_OR_LABEL_RE = re.compile(
    r"\b(exp|expiry|expires|use\s*by|best\s*before|bb|mfg|mfd|manufactur|packed|pkd|"
    r"shelf\s*life|batch|lot|barcode|ingredients?|nutrition|allergen|storage|"
    r"net\s*(?:wt|weight)|price|mrp|www\.|http|www|tel|phone|address|"
    r"made\s*in|country\s*of\s*origin)\b",
    re.IGNORECASE,
)
NON_NAME_WORDS = {
    "ingredients", "nutrition", "allergen", "storage", "directions", "warning",
    "www", "http", "net", "wt", "weight", "mrp", "price", "barcode", "batch",
    "lot", "exp", "expiry", "mfg", "mfd", "best", "before", "use", "by",
    "manufactured", "packed", "shelf", "life", "keep", "refrigerate", "serving",
    "contains", "composition", "dosage", "direction", "made", "product", "of",
}


@dataclass
class ProductFields:
    product_name: str = ""
    name_confidence: float = 0.0
    category: str = "Other"
    category_confidence: float = 0.0
    category_source: str = "default"      # ocr_keyword | default
    batch_number: str = ""
    batch_confidence: float = 0.0
    brand: str = ""
    brand_confidence: float = 0.0
    evidence: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "product_name": self.product_name,
            "name_confidence": round(self.name_confidence, 3),
            "category": self.category,
            "category_confidence": round(self.category_confidence, 3),
            "category_source": self.category_source,
            "batch_number": self.batch_number,
            "batch_confidence": round(self.batch_confidence, 3),
            "brand": self.brand,
            "brand_confidence": round(self.brand_confidence, 3),
            "evidence": self.evidence,
        }


def _normalise(text: str) -> str:
    return " ".join((text or "").strip().split())


def _is_date_or_label_line(text: str) -> bool:
    if parse_date_from_text(text):
        return True
    if find_role_keywords(text):
        return True
    return bool(DATE_OR_LABEL_RE.search(text))


def _letters_ratio(text: str) -> float:
    if not text:
        return 0.0
    letters = sum(1 for c in text if c.isalpha())
    return letters / max(1, len(text))


def _name_plausibility(text: str) -> float:
    """Return 0..1 plausibility that a line is the product/brand name."""
    t = _normalise(text)
    if not t or len(t) < 3 or len(t) > 90:
        return 0.0
    if _is_date_or_label_line(t):
        return 0.0
    letters = _letters_ratio(t)
    if letters < 0.55:
        return 0.0
    words = [w for w in re.split(r"\s+", t) if w]
    if not words:
        return 0.0
    low_words = {re.sub(r"[^a-z]", "", w.lower()) for w in words}
    stop_hits = len(low_words & NON_NAME_WORDS)
    if stop_hits >= 2:
        return 0.0
    digits = sum(1 for c in t if c.isdigit())
    if digits > len(t) * 0.25:
        return 0.0
    if t.endswith(":") or t.endswith(";"):
        return 0.0
    score = 0.55 + 0.25 * letters
    if t.isupper():
        score += 0.10
    if 2 <= len(words) <= 6:
        score += 0.10
    if stop_hits == 1:
        score -= 0.20
    return max(0.0, min(1.0, score))


def _category_from_lines(lines: list[OcrLine]) -> tuple[str, float, str, list[str]]:
    best_category = "Other"
    best_score = 0.0
    best_evidence: list[str] = []
    for line in lines:
        low = _normalise(line.text).lower()
        if not low:
            continue
        for category, keywords in CATEGORY_KEYWORDS.items():
            hits = [kw for kw in keywords if kw in low]
            if not hits:
                continue
            weight = max(keywords[kw] for kw in hits)
            # Category confidence uses the real OCR confidence of the evidence.
            conf = max(0.0, min(1.0, float(line.confidence))) * weight
            if conf > best_score:
                best_score = conf
                best_category = category
                best_evidence = [f"'{hits[0]}' in OCR text: {line.text!r}"]
    if best_score <= 0 or best_score < CATEGORY_MIN_CONFIDENCE:
        # Weak or absent keyword evidence: never force a category.
        return "Other", 0.0, "default", []
    return best_category, min(1.0, best_score), "ocr_keyword", best_evidence


def _batch_from_lines(lines: list[OcrLine]) -> tuple[str, float, list[str]]:
    for line in lines:
        m = BATCH_RE.search(line.text or "")
        if not m:
            continue
        value = m.group(1).strip("-/ ")
        if len(value) < 3 or value.isdigit() and len(value) < 4:
            continue
        return value.upper(), max(0.0, min(1.0, float(line.confidence))), [
            f"batch/lot pattern in OCR text: {line.text!r}"
        ]
    return "", 0.0, []


def _brand_from_lines(lines: list[OcrLine]) -> tuple[str, float, list[str]]:
    """Extract a brand only from an explicit 'Brand:' / 'Manufactured by:' label."""
    for line in lines:
        m = BRAND_RE.search(line.text or "")
        if not m:
            continue
        value = re.split(r"\s{2,}|\||;", m.group(1))[0].strip(" .,-")
        if len(value) < 2 or len(value) > 60:
            continue
        if _is_date_or_label_line(value) or _letters_ratio(value) < 0.5:
            continue
        return value, max(0.0, min(1.0, float(line.confidence))), [
            f"brand label in OCR text: {line.text!r}"
        ]
    return "", 0.0, []


def extract_product_fields(
    lines: list[OcrLine], default_category: str = "Other"
) -> ProductFields:
    """Derive a product name/category/batch from OCR lines without inventing data."""
    usable = [ln for ln in lines if _normalise(ln.text)]
    if not usable:
        return ProductFields(category=default_category)

    # Name: favour larger text near the top of the label, but require real OCR text.
    heights = [max(1.0, float(ln.bbox[2][1] - ln.bbox[0][1])) for ln in usable if ln.bbox and len(ln.bbox) >= 4]
    max_height = max(heights) if heights else 1.0
    best: tuple[float, OcrLine, str] | None = None
    for ln in usable:
        text = _normalise(ln.text)
        plaus = _name_plausibility(text)
        if plaus <= 0:
            continue
        size_norm = 1.0
        if ln.bbox and len(ln.bbox) >= 4:
            h = max(1.0, float(ln.bbox[2][1] - ln.bbox[0][1]))
            size_norm = min(1.0, h / max_height)
        # Earlier OCR lines are usually the product/brand header.
        position_norm = 1.0 / (1.0 + 0.15 * float(ln.image_index))
        conf = max(0.0, min(1.0, float(ln.confidence)))
        score = 0.62 * conf + 0.23 * size_norm + 0.15 * position_norm
        score *= plaus
        if best is None or score > best[0]:
            best = (score, ln, text)

    fields = ProductFields(category=default_category)
    if best is not None:
        score, line, text = best
        fields.product_name = text[:200]
        # The reported name confidence is the OCR confidence discounted by the
        # linguistic plausibility of the line; never an invented value.
        fields.name_confidence = max(
            0.0, min(1.0, float(line.confidence) * _name_plausibility(text))
        )
        fields.evidence.append(f"product name line: {text!r}")

    category, category_conf, source, evidence = _category_from_lines(usable)
    if source == "ocr_keyword":
        fields.category = category
        fields.category_confidence = category_conf
        fields.category_source = source
        fields.evidence.extend(evidence)
    else:
        fields.category = default_category
        fields.category_confidence = 0.0
        fields.category_source = "default"

    batch, batch_conf, batch_evidence = _batch_from_lines(usable)
    if batch:
        fields.batch_number = batch
        fields.batch_confidence = batch_conf
        fields.evidence.extend(batch_evidence)

    brand, brand_conf, brand_evidence = _brand_from_lines(usable)
    if brand:
        fields.brand = brand
        fields.brand_confidence = brand_conf
        fields.evidence.extend(brand_evidence)

    return fields


def compute_field_extraction_score(
    fields: ProductFields,
    has_mfg: bool,
    has_expiry: bool,
    expiry_valid: bool,
) -> tuple[int, list[dict]]:
    """A clearly named 0..100 extraction-quality score.

    This is NOT a food-safety score.  It only describes how completely and
    confidently the requested fields were read from the label.
    """
    parts: list[dict] = []

    def add(component: str, weight: int, norm: float, reason: str) -> None:
        norm = max(0.0, min(1.0, norm))
        parts.append({
            "component": component,
            "weight": weight,
            "normalized": round(norm, 3),
            "contribution": int(round(norm * weight)),
            "reason": reason,
        })

    add("product_name", 35, fields.name_confidence,
        f"Product-name evidence confidence {fields.name_confidence:.2f}. "
        "No name is guessed when OCR text is absent.")
    add("category", 20, fields.category_confidence if fields.category_source == "ocr_keyword" else 0.0,
        "Category identified from label keywords." if fields.category_source == "ocr_keyword"
        else "Category not identifiable from the label; manual selection required.")
    add("manufacturing_date", 10, 1.0 if has_mfg else 0.0,
        "Manufacturing date found with an MFG role." if has_mfg
        else "No manufacturing date identified.")
    add("expiry_date", 25, (1.0 if expiry_valid else 0.35) if has_expiry else 0.0,
        "Expiry date found and valid." if has_expiry and expiry_valid
        else ("Expiry date text found but not valid." if has_expiry
              else "No expiry date identified."))
    add("batch_number", 10, fields.batch_confidence,
        "Batch/lot number found on the label." if fields.batch_number
        else "No batch/lot number identified.")

    total = sum(p["contribution"] for p in parts)
    return max(0, min(100, int(total))), parts
