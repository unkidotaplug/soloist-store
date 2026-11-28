from __future__ import annotations

import io
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageOps


class ProductCompositeError(RuntimeError):
    pass


@lru_cache(maxsize=1)
def _segmentation_session():
    """Reuse the higher-detail general segmentation model across a post."""
    try:
        from rembg import new_session
    except ImportError as exc:  # pragma: no cover - dependency is installed in production
        raise ProductCompositeError("rembg is not installed") from exc
    return new_session("birefnet-general-lite")


def _mask_is_reliable(alpha: Image.Image) -> bool:
    """Reject masks that look like a macro crop, a tiny fragment, or a failed cutout."""
    width, height = alpha.size
    hard_mask = alpha.point(lambda value: 255 if value >= 48 else 0)
    bbox = hard_mask.getbbox()
    if not bbox:
        return False

    left, top, right, bottom = bbox
    box_width = right - left
    box_height = bottom - top
    box_ratio = (box_width * box_height) / (width * height)
    histogram = alpha.histogram()
    foreground_ratio = sum(histogram[48:]) / (width * height)
    touches_edge = (
        left <= width * 0.01
        or top <= height * 0.01
        or right >= width * 0.99
        or bottom >= height * 0.99
    )

    if foreground_ratio < 0.025 or foreground_ratio > 0.82:
        return False
    if box_width / width < 0.48 and box_height / height < 0.48:
        return False
    if touches_edge and (foreground_ratio > 0.20 or box_ratio > 0.34):
        return False
    return True


def _place_original_in_branded_frame(source: Image.Image, background: Image.Image) -> Image.Image:
    """Keep the complete source intact when segmentation would damage the product."""
    canvas = background.convert("RGBA")
    canvas_w, canvas_h = canvas.size
    card_w, card_h = round(canvas_w * 0.88), round(canvas_h * 0.68)
    photo = ImageOps.contain(source.convert("RGB"), (card_w - 24, card_h - 24), Image.Resampling.LANCZOS)

    card = Image.new("RGBA", (photo.width + 24, photo.height + 24), (255, 255, 255, 255))
    card.alpha_composite(photo.convert("RGBA"), (12, 12))
    mask = Image.new("L", card.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, card.width - 1, card.height - 1), radius=18, fill=255)
    card.putalpha(mask)

    x = (canvas_w - card.width) // 2
    y = round(canvas_h * 0.43 - card.height / 2)
    shadow_mask = mask.filter(ImageFilter.GaussianBlur(14)).point(lambda value: round(value * 0.25))
    shadow = Image.new("RGBA", card.size, (20, 20, 20, 0))
    shadow.putalpha(shadow_mask)
    canvas.alpha_composite(shadow, (x + 2, y + 9))
    canvas.alpha_composite(card, (x, y))
    return canvas


def compose_product_photo(source_bytes: bytes, background_path: Path) -> bytes:
    """Remove the source photo background and place the product on store artwork."""
    try:
        from rembg import remove
    except ImportError as exc:  # pragma: no cover - dependency is installed in production
        raise ProductCompositeError("rembg is not installed") from exc

    try:
        # BiRefNet general-lite better separates product silhouettes from textured
        # studio backdrops than the former tiny U2Net model. Keep soft alpha edges
        # and decontaminate colors to avoid gray/white halos around dark items.
        cutout_bytes = remove(
            source_bytes,
            session=_segmentation_session(),
            post_process_mask=True,
            decontaminate=True,
        )
        product = Image.open(io.BytesIO(cutout_bytes)).convert("RGBA")
        source = Image.open(io.BytesIO(source_bytes)).convert("RGB")
        background = Image.open(background_path).convert("RGB")
    except Exception as exc:
        raise ProductCompositeError(f"Could not cut out product: {exc}") from exc

    alpha = product.getchannel("A")
    if not _mask_is_reliable(alpha):
        output = io.BytesIO()
        _place_original_in_branded_frame(source, background).convert("RGB").save(
            output, format="JPEG", quality=94, optimize=True
        )
        return output.getvalue()

    bbox = alpha.point(lambda value: 255 if value >= 8 else 0).getbbox()
    if not bbox:
        raise ProductCompositeError("Background removal returned an empty product")
    source_width, source_height = product.size
    bbox_width = bbox[2] - bbox[0]
    bbox_height = bbox[3] - bbox[1]
    is_detail_crop = bbox_width / source_width < 0.72 and bbox_height / source_height < 0.62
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
