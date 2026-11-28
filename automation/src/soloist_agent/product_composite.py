from __future__ import annotations

import io
from functools import lru_cache
from pathlib import Path

from PIL import Image


class ProductCompositeError(RuntimeError):
    pass


@lru_cache(maxsize=1)
def _segmentation_session():
    """Reuse the lightweight segmentation model across every photo in a post."""
    try:
        from rembg import new_session
    except ImportError as exc:  # pragma: no cover - dependency is installed in production
        raise ProductCompositeError("rembg is not installed") from exc
    return new_session("u2netp")


def compose_product_photo(source_bytes: bytes, background_path: Path) -> bytes:
    """Remove the source photo background and place the product on store artwork."""
    try:
        from rembg import remove
    except ImportError as exc:  # pragma: no cover - dependency is installed in production
        raise ProductCompositeError("rembg is not installed") from exc

    try:
        # Alpha matting was introducing halos and tearing dark edges on shots
        # with multiple garments. A cleaned mask plus color decontamination is
        # more stable for this catalog's mixed studio backgrounds and faux fur.
        cutout_bytes = remove(
            source_bytes,
            session=_segmentation_session(),
            post_process_mask=True,
            decontaminate=True,
        )
        product = Image.open(io.BytesIO(cutout_bytes)).convert("RGBA")
        background = Image.open(background_path).convert("RGB")
    except Exception as exc:
        raise ProductCompositeError(f"Could not cut out product: {exc}") from exc

    alpha = product.getchannel("A")
    bbox = alpha.getbbox()
    if not bbox:
        raise ProductCompositeError("Background removal returned an empty product")
    source_width, source_height = product.size
    bbox_width = bbox[2] - bbox[0]
    bbox_height = bbox[3] - bbox[1]
    is_detail_crop = (
        bbox_width / source_width < 0.85
        and bbox_height / source_height < 0.65
        and (bbox_width * bbox_height) / (source_width * source_height) < 0.40
    )
    product = product.crop(bbox)

    # Fit full products into the central merchandise area, leaving the store
    # footer visible. Close-up detail shots stay smaller so they read as details
    # instead of becoming an oversized, contextless patch of fabric or fur.
    canvas_w, canvas_h = background.size
    width_limit = 0.58 if is_detail_crop else 0.84
    height_limit = 0.48 if is_detail_crop else 0.70
    max_w = round(canvas_w * width_limit)
    max_h = round(canvas_h * height_limit)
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
