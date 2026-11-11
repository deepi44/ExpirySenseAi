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

from .category_classifier import (
    CANONICAL_CATEGORIES, CategoryResult, classify_category, normalize_category,
)
from .date_validation import parse_date_from_text
from .expiry_detection import find_role_keywords
from .ocr_service import OcrLine

# The classifier emits only the four canonical product categories: Medicine,
# Food, Cosmetics and Other. Legacy names (Cosmetic, Personal Care, Baby
# Products, Household) are read-mapped by the classifier for old records.
CATEGORY_NAMES = list(CANONICAL_CATEGORIES)

BATCH_RE = re.compile(
    r"\b(?:batch(?:\s*(?:no\.?|number|#))?|b\.?\s*no\.?|d\.?\s*no\.?|dno|lot(?:\s*no\.?)?|code)"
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
MRP_RE = re.compile(
    r"\b(?:m\.?r\.?p\.?|m\.?r\s*p[r\.]?|max(?:imum)?\s*retail\s*price|price)\s*[:.\-]?(?:\s*(?:rs\.?|inr|₹))?\s*([0-9]+(?:\.[0-9]{1,2})?)\b",
    re.IGNORECASE,
)
DATE_OR_LABEL_RE = re.compile(
    r"\b(exp|expiry|expires|use\s*by|best\s*before|bb|mfg|mfd|manufactur|packed|pkd|incl|tax|taxes|taxcs|inclusive|dno|statutory|license|licence|"
    r"shelf\s*life|batch|lot|barcode|ingredients?|nutrition|allergen|storage|"
    r"net\s*(?:wt|weight)|price|mrp|www\.|http|www|tel|phone|address|"
    r"made\s*in|country\s*of\s*origin)\b",
    re.IGNORECASE,
)
NON_NAME_WORDS = {
    "ingredients", "nutrition", "allergen", "storage", "directions", "warning", "tax", "taxes", "taxcs", "incl", "inclusive", "dno", "all",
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
    category_source: str = "default"      # ocr_keyword | ambiguous | default
    category_needs_confirmation: bool = False
    category_scores: dict[str, float] = field(default_factory=dict)
    category_evidence: list[str] = field(default_factory=list)
    batch_number: str = ""
    batch_confidence: float = 0.0
    brand: str = ""
    brand_confidence: float = 0.0
    mrp: str = ""
    mrp_confidence: float = 0.0
    evidence: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "product_name": self.product_name,
            "name_confidence": round(self.name_confidence, 3),
            "category": self.category,
            "category_confidence": round(self.category_confidence, 3),
            "category_source": self.category_source,
            "category_needs_confirmation": self.category_needs_confirmation,
            "category_scores": {k: round(v, 3) for k, v in self.category_scores.items()},
            "category_evidence": self.category_evidence,
            "batch_number": self.batch_number,
            "batch_confidence": round(self.batch_confidence, 3),
            "brand": self.brand,
            "brand_confidence": round(self.brand_confidence, 3),
            "mrp": self.mrp,
            "mrp_confidence": round(self.mrp_confidence, 3),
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
    if t.startswith("(") or t.startswith("{") or t.startswith("[") or t.endswith(")") or t.endswith("}"):
        return 0.0
    if re.search(r"\b(tax|taxes|taxcs|incl|inclusive|dno|mrp)\b", t, re.IGNORECASE):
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
    dosage_forms = {
        "gel", "cream", "tablets", "tablet", "capsules", "capsule", "syrup",
        "drops", "lotion", "ointment", "suspension", "solution", "injection"
    }
    if len(words) == 1 and low_words & dosage_forms:
        return 0.08

    score = 0.55 + 0.25 * letters
    if t.isupper():
        score += 0.10
    if 2 <= len(words) <= 6:
        score += 0.10
    if stop_hits == 1:
        score -= 0.20
    return max(0.0, min(1.0, score))


def _category_from_lines(lines: list[OcrLine]) -> CategoryResult:
    return classify_category(lines)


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


def _mrp_from_lines(lines: list[OcrLine]) -> tuple[str, float, list[str]]:
    """Extract MRP/price from label if present."""
    for line in lines:
        m = MRP_RE.search(line.text or "")
        if not m:
            continue
        val = m.group(1).strip()
        if val:
            return f"Rs. {val}", max(0.0, min(1.0, float(line.confidence))), [
                f"MRP/price pattern in OCR text: {line.text!r}"
            ]
    return "", 0.0, []


def extract_product_fields(
    lines: list[OcrLine], default_category: str = "Other"
) -> ProductFields:
    """Derive a product name/category/batch from OCR lines without inventing data."""
    default_category = normalize_category(default_category)
    usable = [ln for ln in lines if _normalise(ln.text)]
    if not usable:
        return ProductFields(
            category=default_category, category_needs_confirmation=True,
        )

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
        combined_text = text
        try:
            best_idx = usable.index(line)
            if best_idx + 1 < len(usable):
                nxt = _normalise(usable[best_idx + 1].text)
                if nxt.upper() in {"GEL", "CREAM", "TABLETS", "TABLET", "CAPSULES", "CAPSULE", "SYRUP", "DROPS", "LOTION", "OINTMENT", "SUSPENSION"}:
                    combined_text = f"{text} {nxt}"
        except Exception:
            pass
        fields.product_name = combined_text[:200]
        # The reported name confidence is the OCR confidence discounted by the
        # linguistic plausibility of the line; never an invented value.
        fields.name_confidence = max(
            0.0, min(1.0, float(line.confidence) * _name_plausibility(text))
        )
        fields.evidence.append(f"product name line: {text!r}")

    cat_result = _category_from_lines(usable)
    fields.category_scores = cat_result.scores
    fields.category_evidence = cat_result.evidence
    if cat_result.source in ("ocr_keyword", "ambiguous"):
        fields.category = cat_result.category
        fields.category_confidence = cat_result.confidence
        fields.category_source = cat_result.source
        fields.category_needs_confirmation = cat_result.needs_confirmation
        fields.evidence.extend(cat_result.evidence)
    else:
        fields.category = default_category
        fields.category_confidence = 0.0
        fields.category_source = "default"
        # No reliable evidence: the default is a guess, so the user must
        # explicitly confirm or change it instead of saving silently.
        fields.category_needs_confirmation = True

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

    mrp, mrp_conf, mrp_evidence = _mrp_from_lines(usable)
    if mrp:
        fields.mrp = mrp
        fields.mrp_confidence = mrp_conf
        fields.evidence.extend(mrp_evidence)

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
    add("category", 20,
        fields.category_confidence
        if fields.category_source == "ocr_keyword" and not fields.category_needs_confirmation
        else 0.0,
        "Category identified from label keywords."
        if fields.category_source == "ocr_keyword" and not fields.category_needs_confirmation
        else ("Category evidence is ambiguous; user confirmation required."
              if fields.category_needs_confirmation
              else "Category not identifiable from the label; manual selection required."))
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
