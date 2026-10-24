"""Stage 1 — measurable image quality assessment with OpenCV."""
from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np


@dataclass
class QualityResult:
    blur_score: float          # variance of Laplacian (higher = sharper)
    brightness: float          # mean luminance 0..255
    contrast: float            # std deviation of luminance 0..255
    glare_ratio: float         # fraction of near-white pixels 0..1
    width: int
    height: int
    issues: list[str] = field(default_factory=list)
    guidance: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "blur_score": round(self.blur_score, 2),
            "brightness": round(self.brightness, 2),
            "contrast": round(self.contrast, 2),
            "glare_ratio": round(self.glare_ratio, 4),
            "width": self.width,
            "height": self.height,
            "issues": self.issues,
            "guidance": self.guidance,
        }

    @property
    def score(self) -> float:
        """Normalized 0..1 quality score used by the trust model."""
        blur = min(self.blur_score / 500.0, 1.0)                    # >=500 is sharp
        bright = 1.0 - min(abs(self.brightness - 127.5) / 127.5, 1.0)
        contrast = min(self.contrast / 80.0, 1.0)                   # >=80 std is good
        glare = 1.0 - min(self.glare_ratio / 0.25, 1.0)             # >25% blown-out pixels is bad
        dims = min((self.width * self.height) / (640 * 480), 1.0)   # at least VGA
        return max(0.0, min(1.0, 0.3 * blur + 0.2 * bright + 0.25 * contrast + 0.15 * glare + 0.1 * dims))


def assess_quality(image: np.ndarray) -> QualityResult:
    """Measure blur, brightness, contrast, glare and dimensions. No fabricated values."""
    if image is None or image.size == 0:
        raise ValueError("Empty image passed to quality assessment")

    height, width = image.shape[:2]
    if len(image.shape) == 3:
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    else:
        gray = image.copy()

    blur_score = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    brightness = float(gray.mean())
    contrast = float(gray.std())
    glare_ratio = float(np.count_nonzero(gray >= 245)) / float(gray.size)

    issues: list[str] = []
    guidance: list[str] = []

    if blur_score < 80:
        issues.append("blurry")
        guidance.append("The image looks blurry. Hold the camera steady and refocus on the date label.")
    if brightness < 60:
        issues.append("too dark")
        guidance.append("The image is too dark. Add light or move to a brighter area.")
    elif brightness > 210:
        issues.append("too bright")
        guidance.append("The image is overexposed. Reduce direct light or change the angle.")
    if contrast < 35:
        issues.append("low contrast")
        guidance.append("Low contrast makes text hard to read. Use a plainer background and more even lighting.")
    if glare_ratio > 0.15:
        issues.append("glare/overexposure")
        guidance.append("Glare covers part of the label. Tilt the product to avoid reflections.")
    if width * height < 480 * 360:
        issues.append("low resolution")
        guidance.append("The image resolution is low. Move closer or use a higher-resolution capture.")
    if not issues:
        guidance.append("Image quality looks sufficient for OCR.")

    return QualityResult(
        blur_score=blur_score,
        brightness=brightness,
        contrast=contrast,
        glare_ratio=glare_ratio,
        width=width,
        height=height,
        issues=issues,
        guidance=guidance,
    )
