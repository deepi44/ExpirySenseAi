"""Stage 2 — preprocessing: select suitable variants based on measured quality."""
from __future__ import annotations

import cv2
import numpy as np

from ..services.image_quality import QualityResult

MAX_DIM = 1280  # cap long edge: retains full legibility for printed dates while keeping inference fast


def resize_for_ocr(image: np.ndarray, max_dim: int = MAX_DIM) -> np.ndarray:
    h, w = image.shape[:2]
    long_edge = max(h, w)
    if long_edge <= max_dim:
        return image
    scale = max_dim / long_edge
    return cv2.resize(image, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)


def build_variants(image: np.ndarray, quality: QualityResult) -> dict[str, np.ndarray]:
    """Return {variant_name: image}. Primary is CLAHE (best general contrast for label OCR),
    followed by original and at most one specialized variant matched to measured quality issues."""
    base = resize_for_ocr(image)
    variants: dict[str, np.ndarray] = {}

    gray = cv2.cvtColor(base, cv2.COLOR_BGR2GRAY) if len(base.shape) == 3 else base.copy()

    # CLAHE for low contrast / uneven lighting — highest-accuracy general variant for date stamps
    clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8))
    variants["clahe"] = clahe.apply(gray)
    variants["original"] = base

    # Targeted secondary variant based on measured OpenCV image issues
    if "glare/overexposure" in quality.issues or "too bright" in quality.issues:
        # Adaptive threshold isolates dark print on blown-out or shiny packaging
        variants["adaptive_thresh"] = cv2.adaptiveThreshold(
            cv2.GaussianBlur(gray, (3, 3), 0), 255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 10,
        )
    elif "too dark" in quality.issues:
        # Gamma correction pulls detail out of dark shadows
        gamma = 0.45
        lut = np.array([((i / 255.0) ** (1.0 / gamma)) * 255 for i in range(256)]).astype("uint8")
        variants["gamma"] = cv2.LUT(gray, lut)
    elif "blurry" in quality.issues:
        kernel = np.array([[0, -1, 0], [-1, 5, -1], [0, -1, 0]], dtype=np.float32)
        variants["sharpened"] = cv2.filter2D(gray, -1, kernel)
    elif "low contrast" in quality.issues:
        # Fast edge-preserving filter: eliminates sensor grain in milliseconds
        variants["denoised"] = cv2.bilateralFilter(gray, 5, 50, 50)
    else:
        # Otsu binarization for clean high-contrast black on white print
        _, otsu = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        variants["otsu"] = otsu

    # Strictly limit total variants to 3 to keep latency predictable and CPU bounded
    names = list(variants.keys())[:3]
    return {n: variants[n] for n in names}
