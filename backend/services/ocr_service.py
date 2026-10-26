"""Stage 3 — real OCR with EasyOCR (lazy, cached singleton) + optional Tesseract fallback."""
from __future__ import annotations

import hashlib
import logging
import re
import shutil
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from ..config import settings

logger = logging.getLogger(__name__)

# Tests may inject reader kwargs (e.g. {"gpu": False}) before first use.
reader_args: dict[str, Any] | None = None

# Bump when preprocessing/recognition behaviour changes so stale cached text is
# never reused across incompatible versions.
CACHE_VERSION = "1"
CACHE_MAX_ENTRIES = 128

# A line with a keyword or digits is treated as date evidence and stops the
# extra preprocessing pass. Compiled once, not per request.
date_pattern_re = re.compile(
    r"(\b(exp|mfg|best|use|val|bb|lot|batch)\b|\d{1,4}[./\-]\d{1,4}|\b(19|20)\d{2}\b)",
    re.IGNORECASE,
)


def _image_digest(image: np.ndarray) -> str:
    """Stable content hash for one OCR input variant."""
    contiguous = np.ascontiguousarray(image)
    digest = hashlib.sha256()
    digest.update(str(contiguous.shape).encode())
    digest.update(str(contiguous.dtype).encode())
    digest.update(contiguous.tobytes())
    return digest.hexdigest()


@dataclass
class OcrLine:
    text: str
    confidence: float
    variant: str
    image_index: int
    bbox: list[list[float]] = field(default_factory=list)  # [[x,y] x4] in ORIGINAL image coords


class OcrService:
    """Thread-safe lazy EasyOCR loader. The reader (and its models) is created at most
    once per process and reused for every request."""

    def __init__(self) -> None:
        self._reader: Any = None
        self._lock = threading.Lock()
        self._engine: str = "not_initialized"
        self._error: str | None = None
        self._init_seconds: float = 0.0
        self._tesseract_available: bool | None = None
        # OCR is the dominant cost of a re-analysis. Cache recognized text per
        # (engine, variant pixels) so retries and duplicate uploads are instant.
        self._cache: OrderedDict[str, tuple[tuple[str, float, tuple], ...]] = OrderedDict()
        self._cache_lock = threading.Lock()
        self._cache_hits = 0
        self._cache_misses = 0

    # ---------- state ----------
    @property
    def engine_name(self) -> str:
        return self._engine

    @property
    def last_error(self) -> str | None:
        return self._error

    @property
    def init_seconds(self) -> float:
        return self._init_seconds

    @property
    def initialized(self) -> bool:
        return self._reader is not None

    def tesseract_available(self) -> bool:
        if self._tesseract_available is None:
            available = shutil.which("tesseract") is not None
            if available:
                try:
                    import pytesseract  # noqa: F401
                except ImportError:
                    available = False
            self._tesseract_available = available
        return self._tesseract_available

    def status(self) -> dict:
        return {
            "engine": self._engine,
            "initialized": self.initialized,
            "ready": self.initialized or self.tesseract_available(),
            "error": self._error,
            "init_seconds": round(self._init_seconds, 2),
            "tesseract_fallback_available": self.tesseract_available(),
            "lang_list": settings.ocr_languages,
            "lazy": True,
            "cache": self.cache_stats(),
        }

    # ---------- result cache ----------
    def cache_stats(self) -> dict:
        with self._cache_lock:
            total = self._cache_hits + self._cache_misses
            return {
                "entries": len(self._cache),
                "hits": self._cache_hits,
                "misses": self._cache_misses,
                "hit_rate": round(self._cache_hits / total, 3) if total else 0.0,
            }

    def clear_cache(self) -> None:
        with self._cache_lock:
            self._cache.clear()
            self._cache_hits = 0
            self._cache_misses = 0

    def _cache_get(self, key: str) -> tuple[tuple[str, float, tuple], ...] | None:
        with self._cache_lock:
            value = self._cache.get(key)
            if value is None:
                self._cache_misses += 1
                return None
            self._cache.move_to_end(key)
            self._cache_hits += 1
            return value

    def _cache_put(self, key: str, value: tuple[tuple[str, float, tuple], ...]) -> None:
        with self._cache_lock:
            self._cache[key] = value
            self._cache.move_to_end(key)
            while len(self._cache) > CACHE_MAX_ENTRIES:
                self._cache.popitem(last=False)

    # ---------- engine init ----------
    def _get_reader(self) -> Any:
        with self._lock:
            if self._reader is not None:
                return self._reader
            started = time.time()
            try:
                import easyocr

                langs = [l.strip() for l in settings.ocr_languages.split(",") if l.strip()]
                gpu: bool = False
                if settings.ocr_device in ("auto", "cuda"):
                    try:
                        import torch

                        gpu = bool(torch.cuda.is_available())
                    except Exception:
                        gpu = False
                if settings.ocr_device == "cpu":
                    gpu = False
                kwargs: dict[str, Any] = {"lang_list": langs, "gpu": gpu, "verbose": False}
                if reader_args:
                    kwargs.update(reader_args)
                    kwargs.setdefault("lang_list", langs)
                if settings.ocr_model_dir:
                    kwargs["model_storage_directory"] = settings.ocr_model_dir
                self._reader = easyocr.Reader(**kwargs)
                self._engine = "easyocr"
                self._error = None
                self._init_seconds = time.time() - started
                logger.info("EasyOCR initialized in %.1fs", self._init_seconds)
            except Exception as exc:  # honest failure reporting
                self._engine = "unavailable"
                self._error = f"{type(exc).__name__}: {exc}"
                self._init_seconds = time.time() - started
                logger.exception("EasyOCR initialization failed")
                raise RuntimeError(self._error) from exc
            return self._reader

    def warm_up(self) -> bool:
        """Load the engine at startup (called from app lifespan). Never raises."""
        try:
            self._get_reader()
            return True
        except Exception:
            return False

    # ---------- recognition ----------
    def _recognize_variant(self, engine: str, img: np.ndarray) -> tuple[tuple[str, float, tuple], ...]:
        """Run one OCR pass, returning raw entries in the variant's own coords."""
        entries: list[tuple[str, float, tuple]] = []
        if engine == "easyocr":
            raw = self._reader.readtext(img, detail=1, paragraph=False)
            for bbox, text, conf in raw:
                text = (text or "").strip()
                if not text:
                    continue
                pts = tuple((float(p[0]), float(p[1])) for p in bbox)
                entries.append((text, float(conf), pts))
        else:
            import pytesseract

            data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)
            for i, word in enumerate(data["text"]):
                word = (word or "").strip()
                conf = float(data["conf"][i])
                if not word or conf < 0:
                    continue
                x, y, w, h = (data["left"][i], data["top"][i], data["width"][i], data["height"][i])
                pts = ((x, y), (x + w, y), (x + w, y + h), (x, y + h))
                entries.append((word, conf / 100.0, pts))
        return tuple(entries)

    def run(
        self,
        variants_per_image: list[dict[str, np.ndarray]],
        scales_per_image: list[tuple[float, float]],
    ) -> tuple[list[OcrLine], str]:
        """Run OCR on every variant of every image.

        Bounding boxes from resized variants are mapped back to original-image
        coordinates with the (scale_x, scale_y) of that image. Returns
        (lines, engine_name); raises RuntimeError when no engine can run.
        """
        results: list[OcrLine] = []
        errors: list[str] = []

        engine = ""
        try:
            self._get_reader()
            engine = "easyocr"
        except Exception as exc:
            errors.append(f"easyocr: {exc}")
            if settings.tesseract_fallback and self.tesseract_available():
                engine = "tesseract"
            else:
                raise RuntimeError(
                    "OCR engine unavailable: " + "; ".join(errors)
                    + (" Install models or enable Tesseract fallback." )
                ) from exc

        for idx, (variants, (sx, sy)) in enumerate(zip(variants_per_image, scales_per_image)):
            # Prioritize the most discriminative variant: clahe -> original -> specialized
            ordered_keys = sorted(variants.keys(), key=lambda k: (0 if k == "clahe" else (1 if k == "original" else 2)))
            passes_run = 0
            has_date_evidence = False

            for variant_name in ordered_keys:
                if passes_run >= 2 or (passes_run >= 1 and has_date_evidence):
                    break
                img = variants[variant_name]
                passes_run += 1
                key = f"{CACHE_VERSION}|{engine}|{_image_digest(img)}"
                try:
                    cached = self._cache_get(key)
                    if cached is None:
                        entries = self._recognize_variant(engine, img)
                        self._cache_put(key, entries)
                    else:
                        entries = cached
                except Exception as exc:
                    logger.warning("OCR failed on image %s variant %s: %s", idx, variant_name, exc)
                    errors.append(f"image{idx}/{variant_name}: {exc}")
                    continue

                for text, conf, pts in entries:
                    if has_date_evidence is False and (
                        date_pattern_re.search(text) or any(c.isdigit() for c in text)
                    ):
                        has_date_evidence = True
                    results.append(
                        OcrLine(
                            text=text, confidence=conf, variant=variant_name,
                            image_index=idx,
                            bbox=[[px * sx, py * sy] for px, py in pts],
                        )
                    )

        if not results and errors:
            raise RuntimeError("OCR produced no results. " + "; ".join(errors[:3]))
        return results, engine


ocr_service = OcrService()

