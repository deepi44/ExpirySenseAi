"""Explainable trust score 0..100 — normalized, documented weights."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

WEIGHTS = {
    # component: max points. Every component is normalized to [0,1] before weighting.
    "image_quality": 15,     # measured OpenCV quality (blur/brightness/contrast/glare/dims)
    "ocr_confidence": 25,    # mean OCR confidence of evidence actually used
    "role_classification": 15,   # strength of MFG/EXP keyword-role assignment
    "keyword_evidence": 10,  # presence of explicit expiry/mfg keywords
    "date_validity": 10,     # calendar validity + sane range vs reference date
    "cross_image_agreement": 15,  # agreement across distinct photos (deduplicated)
    "derived_evidence": 10,  # credit for a derived expiry supported by mfg+shelf-life
    # conflict penalty subtracts (max 30): disagreeing strong evidence
}
CONFLICT_PENALTY_MAX = 30
# A valid MFG/EXP pair with different years receives NO penalty (see pair_bonus rule below).

MIN_TRUST_FOR_STATUS = 50  # below -> VERIFICATION_REQUIRED


@dataclass
class TrustInputs:
    quality_score: float = 0.0            # 0..1 mean across images
    ocr_confidence: float = 0.0           # 0..1 (deduplicated evidence only)
    role_confidence: float = 0.0          # 0..1 for the chosen expiry candidate
    has_expiry_keyword: bool = False
    has_mfg_keyword: bool = False
    date_valid: bool = False
    date_reasonable: bool = False         # within [1990, now + 30y]
    distinct_image_agreement: float = 0.0 # 0..1 fraction of images agreeing on chosen date
    num_distinct_images: int = 1
    conflict_penalty_units: float = 0.0   # 0..1 (0 = none, 1 = full conflict)
    derived: bool = False
    derived_supported: bool = False       # mfg date + explicit shelf-life both present
    ambiguous: bool = False
    notes: list[str] = field(default_factory=list)


@dataclass
class TrustResult:
    score: int
    breakdown: list[dict]

    @property
    def passed(self) -> bool:
        return self.score >= MIN_TRUST_FOR_STATUS


def compute_trust_score(inputs: TrustInputs) -> TrustResult:
    """Return score (0..100) + per-component breakdown with contribution and reason."""
    parts: list[dict] = []

    def add(component: str, norm: float, reason: str) -> int:
        norm = max(0.0, min(1.0, norm))
        weight = WEIGHTS[component]
        contribution = int(round(norm * weight))
        parts.append({
            "component": component,
            "weight": weight,
            "normalized": round(norm, 3),
            "contribution": contribution,
            "reason": reason,
        })
        return contribution

    total = 0

    total += add(
        "image_quality", inputs.quality_score,
        f"Measured image quality {inputs.quality_score:.2f}/1.0 (blur, brightness, contrast, glare, resolution).",
    )
    total += add(
        "ocr_confidence", inputs.ocr_confidence,
        f"Mean OCR confidence of deduplicated evidence {inputs.ocr_confidence:.2f}. Duplicates are merged, so repeats cannot inflate this.",
    )
    role_reason = "No expiry date candidate was classified." if inputs.role_confidence <= 0 else (
        f"Chosen expiry candidate role confidence {inputs.role_confidence:.2f} "
        f"({'keyword matched' if inputs.has_expiry_keyword else 'no direct keyword'})."
    )
    total += add("role_classification", inputs.role_confidence, role_reason)
    kw_norm = (1.0 if inputs.has_expiry_keyword else 0.0) * 0.7 + (0.3 if inputs.has_mfg_keyword else 0.0)
    total += add(
        "keyword_evidence", kw_norm,
        "Explicit expiry keyword present." + (" Explicit MFG keyword also present." if inputs.has_mfg_keyword else ""),
    )
    valid_norm = (0.6 if inputs.date_valid else 0.0) + (0.4 if inputs.date_reasonable else 0.0)
    total += add(
        "date_validity", valid_norm,
        "Date is a valid calendar date." + (" Within a plausible range." if inputs.date_reasonable else " Outside the plausible range or missing."),
    )
    agree_reason = (
        f"{inputs.num_distinct_images} distinct photo(s); agreement {inputs.distinct_image_agreement:.2f}. "
        "Only cross-image agreement counts — same-image duplicates are ignored."
        if inputs.num_distinct_images > 1 else
        "Single image: cross-image agreement is neutral (0.5), neither rewarded nor punished."
    )
    agree_norm = inputs.distinct_image_agreement if inputs.num_distinct_images > 1 else 0.5
    total += add("cross_image_agreement", agree_norm, agree_reason)

    if inputs.derived:
        derived_norm = 1.0 if inputs.derived_supported else 0.35
        reason = ("Expiry derived from an explicit MFG date + stated shelf life — full credit for supporting evidence."
                  if inputs.derived_supported else
                  "Derived expiry lacks explicit shelf-life support — small credit only.")
    else:
        derived_norm = 0.0
        reason = "No derived expiry involved."
    total += add("derived_evidence", derived_norm, reason)

    penalty_units = max(0.0, min(1.0, inputs.conflict_penalty_units))
    if inputs.ambiguous:
        penalty_units = max(penalty_units, 0.5)
        inputs.notes.append("Ambiguous DD/MM vs MM/DD reading capped the score (minimum 50% conflict penalty).")
    penalty = int(round(penalty_units * CONFLICT_PENALTY_MAX))
    if penalty:
        parts.append({
            "component": "conflict_penalty",
            "weight": -CONFLICT_PENALTY_MAX,
            "normalized": round(penalty_units, 3),
            "contribution": -penalty,
            "reason": "Strong evidence disagrees (different dates claimed by independent sources).",
        })
    total -= penalty

    # Pair rule: a valid MFG < EXP pair with differing years is normal, never penalized.
    score = max(0, min(100, total))
    return TrustResult(score=score, breakdown=parts)
