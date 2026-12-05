"""QR rendering for pairing codes (pure-Python SVG, no image libraries)."""
from __future__ import annotations

import io


def svg_for(text: str) -> str | None:
    try:
        import qrcode
        from qrcode.image.svg import SvgPathImage
    except ImportError:
        return None
    img = qrcode.make(text, image_factory=SvgPathImage, border=2,
                      error_correction=qrcode.constants.ERROR_CORRECT_M)
    buf = io.BytesIO()
    img.save(buf)
    svg = buf.getvalue().decode("utf-8")
    # drop the XML prolog so it can be inlined in HTML
    return svg[svg.index("<svg"):]
