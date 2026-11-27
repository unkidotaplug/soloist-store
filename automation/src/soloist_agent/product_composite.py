from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageChops


class ProductCompositeError(RuntimeError):
    pass


def compose_product_photo(source_bytes: bytes, background_path: Path) -> bytes:
    """Remove the source photo background and place the product on store artwork."""
    try:
        from rembg import new_session, remove
    except ImportError as exc:  # pragma: no cover - dependency is installed in production
        raise ProductCompositeError("rembg is not installed") from exc

    try:
        session = new_session("u2netp")
        cutout_bytes = remove(source_bytes, session=session, alpha_matting=True,
                              alpha_matting_foreground_threshold=240,
                              alpha_matting_background_threshold=10, alpha_matting_erode_size=10)
        product = Image.open(io.BytesIO(cutout_bytes)).convert("RGBA")
        background = Image.open(background_path).convert("RGB")
    except Exception as exc:
        raise ProductCompositeError(f"Could not cut out product: {exc}") from exc

    alpha = product.getchannel("A")
    bbox = alpha.getbbox()
    if not bbox:
        raise ProductCompositeError("Background removal returned an empty product")
    product = product.crop(bbox)

    # Fit into the central merchandise area, leaving the store footer visible.
    canvas_w, canvas_h = background.size
    max_w, max_h = round(canvas_w * 0.84), round(canvas_h * 0.70)
    scale = min(max_w / product.width, max_h / product.height)
    product = product.resize((max(1, round(product.width * scale)), max(1, round(product.height * scale))), Image.Resampling.LANCZOS)
    x = (canvas_w - product.width) // 2
    y = round(canvas_h * 0.45 - product.height / 2)

    # Soft contact shadow from the cutout alpha, offset slightly downward.
    shadow_alpha = product.getchannel("A").point(lambda value: round(value * 0.18))
    shadow = Image.new("RGBA", product.size, (30, 30, 30, 0))
    shadow.putalpha(shadow_alpha)
    background_rgba = background.convert("RGBA")
    background_rgba.alpha_composite(shadow, (x + 2, y + 9))
    background_rgba.alpha_composite(product, (x, y))

    output = io.BytesIO()
    background_rgba.convert("RGB").save(output, format="JPEG", quality=94, optimize=True)
    return output.getvalue()
