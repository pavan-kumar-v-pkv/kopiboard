"""OCR for copied screenshots, using the OS engine where possible (fast, offline, free).

Order: Apple Vision (macOS) → Windows.Media.Ocr (Windows) → Tesseract → none.
Each backend is optional; get_ocr() returns None if nothing is available.
"""
from __future__ import annotations

import logging
import platform
import shutil
from pathlib import Path
from typing import Callable

log = logging.getLogger("kopiboard.ocr")


def _mac_vision() -> Callable[[Path], str] | None:
    try:
        import Quartz  # noqa: F401
        import Vision
        from Foundation import NSURL
    except ImportError:
        return None

    def run(path: Path) -> str:
        url = NSURL.fileURLWithPath_(str(path))
        handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(url, None)
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        request.setUsesLanguageCorrection_(True)
        ok, err = handler.performRequests_error_([request], None)
        if not ok:
            raise RuntimeError(str(err))
        lines = []
        for obs in request.results() or []:
            cand = obs.topCandidates_(1)
            if cand:
                lines.append(str(cand[0].string()))
        return "\n".join(lines)

    return run


def _windows_ocr() -> Callable[[Path], str] | None:
    try:
        import asyncio
        from winrt.windows.graphics.imaging import BitmapDecoder
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream
    except ImportError:
        return None

    async def _run(data: bytes) -> str:
        stream = InMemoryRandomAccessStream()
        writer = DataWriter(stream)
        writer.write_bytes(data)
        await writer.store_async()
        stream.seek(0)
        decoder = await BitmapDecoder.create_async(stream)
        bitmap = await decoder.get_software_bitmap_async()
        engine = OcrEngine.try_create_from_user_profile_languages()
        if engine is None:
            return ""
        result = await engine.recognize_async(bitmap)
        return "\n".join(line.text for line in result.lines)

    def run(path: Path) -> str:
        return asyncio.run(_run(path.read_bytes()))

    return run


def _tesseract() -> Callable[[Path], str] | None:
    if not shutil.which("tesseract"):
        return None
    try:
        import pytesseract
        from PIL import Image
    except ImportError:
        return None
    return lambda path: pytesseract.image_to_string(Image.open(path))


def get_ocr() -> Callable[[Path], str] | None:
    system = platform.system()
    candidates = []
    if system == "Darwin":
        candidates.append(("apple-vision", _mac_vision))
    if system == "Windows":
        candidates.append(("windows-ocr", _windows_ocr))
    candidates.append(("tesseract", _tesseract))
    for name, factory in candidates:
        fn = factory()
        if fn:
            log.info("OCR backend: %s", name)
            return fn
    log.info("no OCR backend available; images are stored but not text-searchable")
    return None
