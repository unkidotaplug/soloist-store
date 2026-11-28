from __future__ import annotations

from html import escape
import re

from .models import NormalizedProduct, PriceResult
from .pricing import normalize_hashtag


def render_rich_post(
    draft_title: str, post_html: str, media_refs: list[tuple[str, str]]
) -> dict[str, object]:
    """Build Telegram's native Article/RichMessage HTML and attached media map."""
    title = escape(draft_title)
    size_match = re.search(r"Размеры:\s*(.+?)\s*(?:\n|<br\s*/?>)", post_html, re.IGNORECASE)
    sizes = escape(size_match.group(1).strip()) if size_match else "Уточняйте у менеджера"
    price_match = re.search(
        r"Цена:\s*<b>(.*?)</b>\s*<s>(.*?)</s>", post_html, re.IGNORECASE | re.DOTALL
    )
    price = (
        f"Цена: {price_match.group(1)} <s>{price_match.group(2)}</s>"
        if price_match
        else ""
    )
    quote_match = re.search(r"<blockquote>(.*?)</blockquote>", post_html, re.IGNORECASE | re.DOTALL)
    details = quote_match.group(1).strip() if quote_match else ""
    tail = post_html[quote_match.end():].strip() if quote_match else ""
    if details:
        details = details.replace("\r\n", "\n").replace("\n\n", "<br/><br/>").replace("\n", "<br/>")

    manager_html = ""
    for match in re.finditer(r"<b>.*?</b>", tail, re.IGNORECASE | re.DOTALL):
        if "По заказу писать" in match.group(0):
            manager_html = re.sub(r"</?b>", "", match.group(0), flags=re.IGNORECASE).strip()
            tail = tail[:match.start()] + tail[match.end():]
            break
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", tail) if part.strip()]
    tail_parts = [f"<p>{part.replace(chr(10), '<br/>')}</p>" for part in paragraphs]
    if (
        len(paragraphs) >= 2
        and "УСЛОВИЯ ЗАКАЗА" in paragraphs[-2]
        and paragraphs[-1].lstrip().startswith("#")
    ):
        tail_parts.insert(-1, "<br/>")
    tail_html = "".join(tail_parts)

    media: list[dict[str, object]] = []
    media_tags: list[str] = []
    for index, (reference, media_type) in enumerate(media_refs[:10]):
        media_id = f"product_media_{index}"
        media.append({"id": media_id, "media": {"type": media_type, "media": reference}})
        tag = "video" if media_type == "video" else "img"
        media_tags.append(f'<{tag} src="tg://{media_type}?id={media_id}"/>')
    if len(media_tags) > 1:
        # A slideshow is Telegram's native swipeable, one-image-at-a-time gallery.
        media_html = f"<tg-slideshow>{''.join(media_tags)}</tg-slideshow>"
    else:
        media_html = "".join(media_tags)

    text_blocks = [f"<h1><b>{title}</b></h1>", f"<p>Размеры: {sizes}</p>"]
    if price:
        text_blocks.append(f"<h2>{price}</h2>")
    if details:
        text_blocks.append(
            "<details><summary>ПОДРОБНАЯ ИНФОРМАЦИЯ ℹ️</summary>"
            f"<blockquote>{details}</blockquote></details>"
        )
    if manager_html:
        text_blocks.append(f"<h1><b>{manager_html}</b></h1>")
    if tail_html:
        text_blocks.append(tail_html)
    # Let Telegram's article block layout provide the spacing. Explicit <br/>
    # between block elements creates oversized blank gaps in the native client.
    html = media_html + "".join(text_blocks)
    result: dict[str, object] = {"html": html}
    if media:
        result["media"] = media
    return result


CATEGORY_LABELS = {
    "tshirt": "Футболка",
    "longsleeve": "Лонгслив",
    "sweater": "Кофта",
    "jeans": "Джинсы",
    "shorts": "Шорты",
    "jacket": "Куртка",
    "shoes": "Обувь",
    "super_heavy_shoes": "Ботинки",
    "accessory": "Аксессуар",
    "other": "Одежда",
}

TITLE_HASHTAGS: tuple[tuple[str, str], ...] = (
    (r"^Футболка\b", "Футболка"),
    (r"^Лонгслив\b", "Лонгслив"),
    (r"^Худи\b", "Худи"),
    (r"^Зипхуди\b", "Зипхуди"),
    (r"^Кофта\b", "Кофта"),
    (r"^Свитер\b", "Свитер"),
    (r"^Кардиган\b", "Кофта"),
    (r"^Поло\b", "Поло"),
    (r"^Рубашка\b", "Рубашка"),
    (r"^Бомбер\b", "Бомбер"),
    (r"^Куртка\b", "Куртка"),
    (r"^Пальто\b", "Пальто"),
    (r"^Джинсы\b", "Джинсы"),
    (r"^(?:Штаны|Брюки)\b", "Штаны"),
    (r"^Шорты\b", "Шорты"),
    (r"^Ботинки\b", "Ботинки"),
    (r"^Кроссовки\b", "Кроссовки"),
    (r"^Обувь\b", "Обувь"),
    (r"^Кепка\b", "Кепка"),
    (r"^Шапка\b", "Шапка"),
    (r"^Шарф\b", "Шарф"),
    (r"^Перчатки\b", "Перчатки"),
    (r"^Сумка\b", "Сумка"),
    (r"^Кошел[её]к\b", "Кошелек"),
    (r"^(?:Цепь|Ожерелье)\b", "Цепь"),
    (r"^Браслет\b", "Браслет"),
    (r"^Очки\b", "Очки"),
)

# Exact spellings already used in @soloist_store. Keys are normalized and casefolded.
BRAND_HASHTAGS = {
    "rickowens": "RickOwens",
    "balenciaga": "Balenciaga",
    "enfantsrichesdeprimes": "ENFANTSRICHESDEPRIMES",
    "undercover": "Undercover",
    "ifsixwasnine": "IfSixWasNine",
    "lgb": "LGB",
    "numbernine": "NumberNine",
    "hystericglamour": "HystericGlamour",
    "chromehearts": "ChromeHearts",
    "14thaddiction": "14THADDICTION",
    "jadedlondon": "JadedLondon",
    "martinerose": "MartineRose",
    "maisonmargiela": "MaisonMargiela",
    "anndemeulemeester": "ANNDEMEULEMEESTER",
    "palyhollywood": "PALYHOLLYWOOD",
    "grailzproject": "GRAILZPROJECT",
    "rafsimons": "RafSimons",
    "saintlaurent": "SaintLaurent",
    "acnestudios": "AcneStudios",
    "viviennewestwood": "VivienneWestwood",
    "borisbidjansaberi": "BorisBidjan",
    "carlchristianpoell": "carlchristianpoell",
    "maisonmiharayasuhiro": "MaisonMihara",
    "thugclub": "ThugClub",
    "vetements": "Vetements",
    "yen": "Yen",
    "yuen": "YUEN",
    "opium": "OPIUM",
    "nofaithstudios": "NoFaithStudios",
}


def _category_hashtag(product: NormalizedProduct) -> str:
    for pattern, hashtag in TITLE_HASHTAGS:
        if re.search(pattern, product.title, flags=re.IGNORECASE):
            return hashtag
    return CATEGORY_LABELS.get(product.category, "Одежда")


def _brand_hashtag(brand: str) -> str:
    without_noise = re.sub(r"\b(?:ARCHIVE|TYPE)\b", "", brand, flags=re.IGNORECASE)
    tokens = re.findall(r"[0-9A-Za-zÀ-ÖØ-öø-ÿА-Яа-яЁё]+", without_noise)
    latin_tokens = [token for token in tokens if not re.search(r"[А-Яа-яЁё]", token)]
    normalized = normalize_hashtag(" ".join(latin_tokens))
    folded = normalized.casefold()
    exact = BRAND_HASHTAGS.get(folded)
    if exact:
        return exact
    # Normalizers may occasionally include a model after the brand. Match the
    # longest known catalog key at the beginning and never leak that model into the tag.
    for key in sorted(BRAND_HASHTAGS, key=len, reverse=True):
        if folded.startswith(key):
            return BRAND_HASHTAGS[key]
    return normalized


def render_post(product: NormalizedProduct, price: PriceResult) -> str:
    title = escape(product.title)
    sizes = escape(product.sizes or "Уточняйте у менеджера")
    hashtags = [normalize_hashtag(_category_hashtag(product))]
    if product.brand:
        hashtags.append(_brand_hashtag(product.brand))
    tag_line = " ".join(f"#{tag}" for tag in hashtags if tag)
    return (
        f"<b>{title}</b>\n\n"
        f"Размеры: {sizes}\n\n"
        f"Цена: <b>{price.sale_price}₽</b> <s>{price.old_price}₽</s>\n\n"
        "<blockquote>Товар поставляется 1в1 к оригиналу, все бирки и гравировки присутствуют.\n\n"
        "Достанем почти любую вашу расцветку, узнавайте подробности у менеджера.\n\n"
        "Доставка до вашего города доступна любой почтой. Доп.фото и наличие уточняйте у менеджера.</blockquote>\n\n"
        '<b><a href="https://t.me/soloist_store/392">УСЛОВИЯ ЗАКАЗА</a> | '
        '<a href="https://t.me/soloist_chat">ЧАТ</a> | '
        '<a href="https://t.me/soloist_store/430">РЕФЕРАЛЬНАЯ СИСТЕМА</a> | '
        '<a href="https://t.me/+0rO9_6De0eE0YjIy">НАЛИЧИЕ</a> | '
        '<a href="https://t.me/otzivi_soloist">ОТЗЫВЫ</a></b>\n\n'
        '<b>По заказу писать <a href="https://t.me/USERSOLOIST">MANAGER</a></b>\n\n'
        f"{tag_line}"
    )
