"""OCR result caching: repeated variants must not be recognized twice."""
from __future__ import annotations

import numpy as np

from backend.services.ocr_service import OcrService


def _variant(value: int) -> np.ndarray:
    return np.full((48, 120, 3), value, dtype=np.uint8)


def test_repeated_variant_is_served_from_cache(monkeypatch):
    service = OcrService()
    service._get_reader = lambda: object()  # type: ignore[method-assign]

    calls: list[int] = []

    def fake_recognize(engine: str, img: np.ndarray):
        calls.append(int(img[0, 0, 0]))
        return (("EXP 12/2027", 0.9, ((0, 0), (10, 0), (10, 5), (0, 5))),)

    monkeypatch.setattr(service, "_recognize_variant", fake_recognize)

    first, engine = service.run([{"clahe": _variant(7)}], [(1.0, 1.0)])
    second, _ = service.run([{"clahe": _variant(7)}], [(2.0, 3.0)])

    assert engine == "easyocr"
    assert calls == [7], "second run must reuse the cached OCR pass"
    assert [line.text for line in first] == [line.text for line in second]
    assert first[0].bbox == [[0.0, 0.0], [10.0, 0.0], [10.0, 5.0], [0.0, 5.0]]
    assert second[0].bbox == [[0.0, 0.0], [20.0, 0.0], [20.0, 15.0], [0.0, 15.0]]

    stats = service.cache_stats()
    assert stats["hits"] == 1
    assert stats["misses"] == 1


def test_different_pixels_are_not_shared(monkeypatch):
    service = OcrService()
    service._get_reader = lambda: object()  # type: ignore[method-assign]

    calls: list[int] = []
    monkeypatch.setattr(
        service,
        "_recognize_variant",
        lambda engine, img: (calls.append(int(img[0, 0, 0])) or ()),
    )

    service.run([{"clahe": _variant(1)}], [(1.0, 1.0)])
    service.run([{"clahe": _variant(2)}], [(1.0, 1.0)])

    assert calls == [1, 2]
    assert service.cache_stats()["hits"] == 0
