"""Dynamic QR codes.

"Dynamic" is the whole feature and it is worth being precise about what it means:
the QR encodes the **short URL**, never the destination. That is what lets the
owner change where a printed code sends people, and it is why encoding
`default_url` directly would quietly destroy the product.

segno is used because it is pure Python with no native dependencies and no
Pillow, so nothing has to be compiled at deploy time.
"""

import io

import segno

# Medium recovery: ~15% of the symbol can be damaged and still scan. Enough for
# a code that ends up on a poster or a sticker, without inflating the module
# count the way high recovery would.
ERROR_CORRECTION = "m"


def svg(data: str, scale: int = 6, dark: str = "#0f172a", border: int = 2) -> str:
    """Render `data` as an SVG QR code.

    SVG rather than PNG so it stays sharp at any print size, and so it can be
    styled by the dashboard without regenerating anything.
    """
    code = segno.make(data, error=ERROR_CORRECTION)

    buffer = io.BytesIO()
    code.save(
        buffer,
        kind="svg",
        scale=scale,
        border=border,
        dark=dark,
        light=None,  # transparent, so it sits on any background
        xmldecl=False,  # embeddable directly in HTML
        svgclass=None,
        lineclass=None,
    )
    return buffer.getvalue().decode("utf-8")
