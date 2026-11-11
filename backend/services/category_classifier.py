"""Explainable, evidence-weighted product category classification.

Only four canonical product categories are emitted: Medicine, Food, Cosmetics
and Other.  Legacy category names remain valid for already-saved records, but
every new OCR-based detection resolves to one of the four canonical names.

Detection is grouped by the kind of evidence found on the label:

* anchors   - distinctive product/active-ingredient words (strong evidence)
* labels    - regulatory/nutrition/use statements typical of a category
* support   - context words that only count together with other evidence
* context   - weak usage hints

Design rules:
* A single generic word ("organic", "water", "vitamin", "household") is never
  enough on its own.
* One anchor may classify alone when OCR confidence is adequate; a low-confidence
  anchor still requires user confirmation.
* Two or more supporting terms can suggest a category but are always flagged for
  confirmation.
* Contradictory anchors return the leading category flagged as needing
  confirmation instead of silently choosing one.
* Nothing is ever defaulted to Food.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .ocr_service import OcrLine

CANONICAL_CATEGORIES: tuple[str, ...] = ("Medicine", "Food", "Cosmetics", "Other")

# Read-mapping for values saved before the canonical taxonomy was introduced.
LEGACY_CATEGORY_ALIASES: dict[str, str] = {
    "Medicine": "Medicine",
    "Food": "Food",
    "Cosmetics": "Cosmetics",
    "Cosmetic": "Cosmetics",
    "Personal Care": "Cosmetics",
    "Other": "Other",
    "Baby Products": "Other",
    "Household": "Other",
}


def normalize_category(value: str | None, default: str = "Other") -> str:
    """Map any stored/legacy category value to the canonical four.

    Unknown values fall back to ``default`` instead of being invented as a new
    category. This never mutates stored data; it is a read/comparison helper.
    """
    if not value:
        return default
    return LEGACY_CATEGORY_ALIASES.get(str(value).strip(), default)


# Evidence group -> (weight, terms). Anchors are decisive product indicators.
ANCHOR_WEIGHT = 0.82
LABEL_WEIGHT = 0.55
SUPPORT_WEIGHT = 0.30
CONTEXT_WEIGHT = 0.18

GROUPS: dict[str, dict[str, tuple[float, tuple[str, ...]]]] = {
    "Medicine": {
        # Branded/generic active ingredients are the most decisive signal.
        "active ingredient": (ANCHOR_WEIGHT, (
            "paracetamol", "acetaminophen", "ibuprofen", "aspirin", "amoxicillin",
            "azithromycin", "cetirizine", "levocetirizine", "metformin", "omeprazole",
            "pantoprazole", "ranitidine", "diclofenac", "nimesulide", "aceclofenac",
            "dextromethorphan", "guaifenesin", "chlorpheniramine", "levothyroxine",
            "atorvastatin", "losartan", "amlodipine", "salbutamol", "insulin",
            "oral rehydration", "ors", "folic acid", "ascorbic acid", "ferrous",
            "antacid", "antihistamine", "antibiotic", "antifungal", "antiviral",
            "analgesic", "antiseptic", "antimalarial", "antidiabetic",
            "clindamycin", "nicotinamide", "erythromycin", "doxycycline", "tetracycline",
            "adapalene", "tretinoin", "benzoyl peroxide", "mupirocin", "clotrimazole",
            "ketoconazole", "miconazole", "terbinafine", "permethrin", "betamethasone",
            "hydrocortisone", "clobetasol", "fusidic acid", "ofloxacin", "ciprofloxacin",
        )),
        # Dosage forms are decisive when they appear as a product form.
        "dosage form": (ANCHOR_WEIGHT, (
            "tablet", "tablets", "capsule", "capsules", "syrup", "suspension",
            "injection", "inhaler", "lozenge", "suppository", "medicated ointment",
            "medicated cream", "eye drops", "ear drops", "nasal drops",
            "medicated gel", "topical gel", "oral gel", "ointment", "medicated ointment", "medicated cream", "topical", "topical solution",
        )),
        "dosage statement": (LABEL_WEIGHT, (
            "each tablet contains", "each capsule contains", "each 5 ml contains",
            "each 10 ml contains", "dosage", "dose", "dosage form",
            "schedule h", "schedule g", "rx only", "prescription", "drug licence",
            "therapeutic", "pharmacopoeia", "usp", "ip", "bp",
            "for external use only", "d.m.f", "b.p", "i.p", "mfg. lic. no", "mfg lic",
        )),
        "symptom/use": (SUPPORT_WEIGHT, (
            "fever", "pain relief", "pain", "cough", "cold", "allergy", "infection",
            "blood pressure", "diabetes", "acidity", "constipation", "diarrhoea",
            "diarrhea", "nausea", "inflammation", "medical", "health",
            "acne", "pimples", "skin infection", "wound", "bacterial", "antibacterial", "gel",
            # These can also be food/supplement terms: supporting evidence only.
            "vitamin", "supplement", "multivitamin", "drops", "mg", "mcg", "iu",
        )),
    },
    "Food": {
        "edible product": (ANCHOR_WEIGHT, (
            "milk", "almond milk", "soy milk", "oat milk", "juice", "yogurt",
            "yoghurt", "curd", "cheese", "butter", "ghee", "paneer", "ice cream",
            "bread", "rice", "flour", "cereal", "biscuit", "biscuits", "cookie",
            "cookies", "chocolate", "candy", "candies", "snack", "snacks", "chips", "namkeen", "papad", "sauce", "ketchup",
            "jam", "honey", "egg", "eggs", "meat", "chicken", "fish", "fruit",
            "fruits", "vegetable", "vegetables", "pasta", "noodle", "noodles", "soup", "beverage", "soda", "beer",
            "wine", "tea", "coffee", "masala", "pickle", "baby food",
            "infant formula", "maple syrup", "corn syrup", "golden syrup",
            "olive oil", "sunflower oil", "mustard oil", "coconut oil",
            "vegetable oil", "cooking oil", "peanut butter", "mayonnaise",
            "vinegar", "oats", "muesli", "granola", "tofu", "lentils", "dal",
            "beans", "pulses", "vermicelli", "sugar", "salt",
        )),
        "nutrition statement": (ANCHOR_WEIGHT, (
            "nutrition facts", "nutritional information", "nutrition information",
            "fssai",
        )),
        "nutrition label": (LABEL_WEIGHT, (
            "serving size", "servings per container", "per 100 g", "per 100g",
            "per 100 ml", "per 100ml", "total fat", "saturated fat",
            "carbohydrate", "dietary fibre", "dietary fiber",
            "net wt", "net weight", "net qty", "allergen", "best before",
            "use by", "energy", "kcal", "kj",
        )),
        "food context": (SUPPORT_WEIGHT, (
            "organic", "natural", "protein", "almond", "soy", "oat", "wheat",
            "grain", "spice", "water", "oil", "food", "drink", "dairy", "vegan",
            "vegetarian", "gluten", "energy", "serving", "gummies", "ready to eat",
            "edible", "refrigerate after opening", "no preservatives",
        )),
    },
    "Cosmetics": {
        "cosmetic product": (ANCHOR_WEIGHT, (
            "lipstick", "lip balm", "mascara", "foundation", "makeup", "concealer",
            "blush", "eyeliner", "kajal", "eyeshadow", "primer", "nail polish",
            "nail paint", "perfume", "eau de parfum", "deodorant", "antiperspirant",
            "shampoo", "conditioner", "hair oil", "hair serum", "hair colour",
            "hair color", "hair dye", "face wash", "face cream", "moisturizer",
            "moisturiser", "lotion", "body lotion", "body wash", "shower gel",
            "cleanser", "toner", "serum", "sunscreen", "sunblock", "shaving cream",
            "shaving gel", "shaving foam", "aftershave", "toothpaste", "toothbrush",
            "toothbrushes", "mouthwash", "soap", "hand wash", "sanitizer", "sanitiser", "wet wipes",
            "baby wipes", "baby lotion", "baby shampoo", "baby oil", "talcum powder",
            "compact powder", "setting spray", "beard oil", "tea tree oil",
            "aloe vera gel", "body oil",
        )),
        "cosmetic use": (LABEL_WEIGHT, (
            "for external use only", "dermatologically tested", "patch test",
            "broad spectrum", "spf", "pa+", "uva", "uvb", "anti-aging",
            "anti-ageing", "rinse thoroughly", "lather", "massage into",
            "apply evenly", "skin care", "skincare", "hair care",
        )),
        "cosmetic ingredient": (SUPPORT_WEIGHT, (
            "aqua", "glycerin", "glycerine", "sodium lauryl sulfate",
            "sodium laureth sulfate", "dimethicone", "paraben", "phenoxyethanol",
            "shea butter", "cocoa butter", "aloe vera", "hyaluronic acid",
            "niacinamide", "argan oil", "jojoba", "lanolin", "petrolatum",
            "zinc oxide", "titanium dioxide", "glycolic acid", "retinol",
            "fragrance", "parfum", "essential oil", "beauty", "cosmetic",
            "cosmetics", "personal care",
        )),
    },
    "Other": {
        "household product": (ANCHOR_WEIGHT, (
            "detergent", "dishwash", "dish soap", "dishwasher", "floor cleaner", "toilet cleaner",
            "glass cleaner", "surface cleaner", "disinfectant", "bleach", "laundry",
            "fabric softener", "washing powder", "air freshener", "mosquito repellent",
            "insect repellent", "trash bag", "garbage bag", "aluminium foil",
            "paper towel", "paper towels", "tissue paper", "toilet paper", "diaper",
            "diapers", "nappy", "nappies", "pacifier", "battery", "batteries",
            "light bulb", "light bulbs", "candle", "candles", "matchbox", "car polish",
        )),
        "non-consumable context": (SUPPORT_WEIGHT, (
            "household", "home", "cleaning", "kitchen", "baby", "wipes", "spray",
            "refill", "refills", "disposable", "storage", "foil", "corrosive", "flammable",
            "hazardous", "not for consumption", "keep out of reach of children",
        )),
    },
}

# A term can be preceded by a qualifier that changes its meaning (maple syrup,
# tea tree, ...). The qualifier is skipped for that category only.
TERM_EXCLUSIONS: dict[tuple[str, str], tuple[str, ...]] = {
    ("Medicine", "syrup"): ("maple ", "corn ", "golden ", "date ", "rose ", "chocolate "),
    ("Food", "tea"): ("tea tree ",),
    ("Food", "oil"): ("essential ",),
}

# A single anchor must clear this confidence-weighted score on its own.
ANCHOR_MIN_SCORE = 0.45
MIN_CONFIDENCE = 0.35
AMBIGUITY_MARGIN = 0.15
GROUP_BONUS = 0.10
MAX_GROUP_BONUS = 0.20
MAX_SUPPORT_CONFIDENCE = 0.50

_WORD_RE_CACHE: dict[str, re.Pattern[str]] = {}


def _phrase_re(phrase: str) -> re.Pattern[str]:
    pattern = _WORD_RE_CACHE.get(phrase)
    if pattern is None:
        pattern = re.compile(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])")
        _WORD_RE_CACHE[phrase] = pattern
    return pattern


def _term_present(text: str, category: str, term: str) -> bool:
    exclusions = TERM_EXCLUSIONS.get((category, term), ())
    for match in _phrase_re(term).finditer(text):
        prefix = text[: match.start()]
        if exclusions and any(prefix.endswith(item) for item in exclusions):
            continue
        return True
    return False


@dataclass
class CategoryResult:
    category: str = "Other"
    confidence: float = 0.0
    source: str = "default"  # ocr_keyword | ambiguous | default
    needs_confirmation: bool = False
    scores: dict[str, float] = field(default_factory=dict)
    evidence: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "category": self.category,
            "confidence": round(self.confidence, 3),
            "source": self.source,
            "needs_confirmation": self.needs_confirmation,
            "scores": {k: round(v, 3) for k, v in self.scores.items()},
            "evidence": self.evidence,
        }


def classify_category(lines: list[OcrLine], default_category: str = "Other") -> CategoryResult:
    """Classify from OCR lines using weighted, grouped, explainable evidence."""
    default_category = normalize_category(default_category)
    scores: dict[str, float] = {name: 0.0 for name in CANONICAL_CATEGORIES}
    anchor_scores: dict[str, float] = {name: 0.0 for name in CANONICAL_CATEGORIES}
    groups_hit: dict[str, set[str]] = {name: set() for name in CANONICAL_CATEGORIES}
    evidence: list[str] = []
    hit_terms: set[tuple[str, str]] = set()

    for line in lines:
        text = " ".join((line.text or "").lower().split())
        if not text:
            continue
        try:
            confidence = max(0.0, min(1.0, float(line.confidence)))
        except (TypeError, ValueError):
            confidence = 0.0
        if confidence <= 0:
            continue

        for category, groups in GROUPS.items():
            for group, (weight, terms) in groups.items():
                for term in terms:
                    key = (category, term)
                    if key in hit_terms or not _term_present(text, category, term):
                        continue
                    hit_terms.add(key)
                    groups_hit[category].add(group)
                    contribution = weight * confidence
                    scores[category] += contribution
                    if group in ("active ingredient", "dosage form", "edible product",
                                 "cosmetic product", "household product",
                                 "nutrition statement"):
                        anchor_scores[category] += contribution
                    evidence.append(
                        f"{category}: {group} term '{term}' in {line.text!r}"
                    )

    for category, groups in groups_hit.items():
        extra = max(0, len(groups) - 1)
        scores[category] = min(
            1.0, scores[category] + min(MAX_GROUP_BONUS, GROUP_BONUS * extra)
        )

    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    top_category, top_score = ranked[0]
    second_category, second_score = ranked[1] if len(ranked) > 1 else ("Other", 0.0)

    top_is_decisive = anchor_scores[top_category] >= ANCHOR_MIN_SCORE
    second_is_decisive = anchor_scores[second_category] >= ANCHOR_MIN_SCORE

    # Not enough evidence for any category: do not guess, ask the user.
    if top_score < MIN_CONFIDENCE or (not top_is_decisive and top_score < 0.55):
        return CategoryResult(
            category=default_category,
            confidence=0.0,
            source="default",
            needs_confirmation=True,
            scores=scores,
            evidence=evidence,
        )

    # Two credible, conflicting product types (e.g. "milk shampoo").
    if (
        top_is_decisive
        and second_is_decisive
        and (top_score - second_score) < AMBIGUITY_MARGIN
    ):
        return CategoryResult(
            category=top_category,
            confidence=round(top_score, 3),
            source="ambiguous",
            needs_confirmation=True,
            scores=scores,
            evidence=evidence
            + [
                f"Conflicting evidence: {top_category}={top_score:.2f}, "
                f"{second_category}={second_score:.2f}; user confirmation required."
            ],
        )

    # Supporting-only evidence can suggest a category but never confirm it.
    if not top_is_decisive:
        return CategoryResult(
            category=top_category,
            confidence=round(min(MAX_SUPPORT_CONFIDENCE, top_score), 3),
            source="ambiguous",
            needs_confirmation=True,
            scores=scores,
            evidence=evidence
            + [
                f"Only supporting terms for {top_category}; "
                "user confirmation required."
            ],
        )

    return CategoryResult(
        category=top_category,
        confidence=round(min(0.98, top_score), 3),
        source="ocr_keyword",
        needs_confirmation=False,
        scores=scores,
        evidence=evidence,
    )
