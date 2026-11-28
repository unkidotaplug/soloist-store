import unittest

from soloist_agent.product_composite import ProductCompositeError
from soloist_agent.models import Draft, PriceResult
from soloist_agent.telegram_bot import TelegramAPI, TelegramAPIError


class RecordingTelegramAPI(TelegramAPI):
    def __init__(self) -> None:
        super().__init__("test-token")
        self.calls: list[tuple[str, dict]] = []
        self.multipart_calls: list[tuple[str, dict, list]] = []

    async def call(self, method: str, payload: dict | None = None):
        self.calls.append((method, payload or {}))
        if method == "getFile":
            return {"file_path": "photos/file.jpg"}
        return {"message_id": 1}

    async def call_multipart(self, method: str, fields: dict, files: list):
        self.multipart_calls.append((method, fields, files))
        return {
            "message_id": 1,
            "rich_message": {"blocks": [{"type": "collage", "blocks": [
                {"type": "photo", "photo": [{"file_id": "small"}, {"file_id": "permanent-file-id"}]}
            ]}]},
        }

    async def _composite_media(self, media: list[str]) -> list[tuple[str, str, str, bytes]]:
        return [(f"photo{index}", f"photo{index}.jpg", "image/jpeg", b"composite") for index, _ in enumerate(media)]


class RefreshingTelegramAPI(RecordingTelegramAPI):
    def __init__(self) -> None:
        super().__init__()
        self.refreshed = False

    async def _refresh_media(self, draft: Draft) -> list[str]:
        self.refreshed = True
        return ["https://fresh.example/one.jpg", "https://fresh.example/two.jpg"]

    async def _composite_media(self, media: list[str]) -> list[tuple[str, str, str, bytes]]:
        if not self.refreshed:
            raise ProductCompositeError("expired source photo")
        return [(f"photo{index}", f"photo{index}.jpg", "image/jpeg", b"composite") for index, _ in enumerate(media)]


class BrokenTelegramAPI(RecordingTelegramAPI):
    async def _refresh_media(self, draft: Draft) -> list[str]:
        return []

    async def _composite_media(self, media: list[str]):
        raise ProductCompositeError("broken media")


async def async_video_media(_media: list[str]) -> list[tuple[str, str, str, bytes]]:
    return [("video0", "item.mp4", "video/mp4", b"original-video-bytes")]


class TelegramDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_composited_media_is_sent_as_native_article_without_business_mode(self) -> None:
        api = RecordingTelegramAPI()
        draft = Draft(
            id=5,
            source="telegram",
            external_id="ikarushop:5001",
            source_url="https://t.me/ikarushop/5001",
            title="Кофта Undercover",
            post_html="<b>Кофта Undercover</b>",
            media=["already-composited-file-id"],
            price=PriceResult(4490, 7990, 44, 0, 0, 4990, 4490),
            media_composited=True,
        )

        await api.send_draft(123, draft)

        send_call = next((payload for method, payload in api.calls if method == "sendRichMessage"), None)
        self.assertIsNotNone(send_call)
        self.assertIn("tg://photo?id=product_media_0", send_call["rich_message"]["html"])
        self.assertFalse(any("business_connection_id" in payload for _, payload in api.calls))
        self.assertFalse(api.multipart_calls)

    async def test_source_photo_is_composited_and_sent_as_native_article(self) -> None:
        api = RecordingTelegramAPI()
        draft = Draft(
            id=42,
            source="telegram",
            external_id="ikarushop:4993",
            source_url="https://t.me/ikarushop/4993",
            title="Худи PALY HOLLYWOOD",
            post_html=(
                "<b>Худи PALY HOLLYWOOD</b>\n\nРазмеры: S-XXL\n\n"
                "Цена: <b>4490₽</b> <s>8990₽</s>\n\n"
                "<blockquote>Условия и подробности.</blockquote>\n\n"
                "<b>По заказу писать MANAGER</b>"
            ),
            media=["https://cdn.example/photo.jpg"],
            price=PriceResult(4490, 8990, 50, 0, 0, 4400, 4400),
        )

        await api.send_draft(123, draft)

        method, fields, _ = api.multipart_calls[0]
        self.assertEqual(method, "sendRichMessage")
        article_html = fields["rich_message"]["html"]
        self.assertIn("<h1><b>Худи PALY HOLLYWOOD</b></h1>", article_html)
        self.assertLess(article_html.index("<img src=\"tg://photo"), article_html.index("<h1><b>Худи PALY HOLLYWOOD"))
        self.assertIn("<h2>Цена: 4490₽ <s>8990₽</s></h2>", article_html)
        self.assertIn("<details>", article_html)
        self.assertNotIn("Черновик", str(api.calls))
        self.assertNotIn("#42", str(api.calls))

    async def test_video_is_uploaded_unchanged_inside_native_article(self) -> None:
        api = RecordingTelegramAPI()
        api._composite_media = async_video_media
        draft = Draft(
            id=12,
            source="telegram",
            external_id="ikarushop:5020",
            source_url="https://t.me/ikarushop/5020",
            title="Видео товара",
            post_html="Текст с эмодзи ✅ и <a href=\"https://t.me/example\">ссылкой</a>",
            media=["https://cdn.example/item.mp4"],
            price=PriceResult(4490, 8990, 50, 0, 0, 0, 0),
        )

        await api.send_draft(123, draft)

        method, fields, files = api.multipart_calls[0]
        self.assertEqual(method, "sendRichMessage")
        self.assertIn('<video src="tg://video?id=product_media_0"/>', fields["rich_message"]["html"])
        self.assertEqual(files[0][3], b"original-video-bytes")

    async def test_expired_urls_are_refreshed_and_file_ids_are_returned(self) -> None:
        api = RefreshingTelegramAPI()
        draft = Draft(
            id=8,
            source="telegram",
            external_id="ikarushop:5006",
            source_url="https://t.me/ikarushop/5006",
            title="Кофта Undercover",
            post_html="<b>Кофта Undercover</b>",
            media=["https://expired.example/photo.jpg"],
            price=PriceResult(4490, 7990, 44, 0, 0, 4990, 4490),
        )

        file_ids = await api.send_draft(123, draft)

        self.assertEqual(file_ids, ["permanent-file-id"])
        self.assertEqual(api.multipart_calls[-1][0], "sendRichMessage")
        self.assertNotIn("Фото:", str(api.multipart_calls))

    async def test_total_media_failure_never_sends_raw_urls_as_text(self) -> None:
        api = BrokenTelegramAPI()
        draft = Draft(
            id=8,
            source="telegram",
            external_id="ikarushop:5006",
            source_url="https://t.me/ikarushop/5006",
            title="Кофта Undercover",
            post_html="<b>Кофта Undercover</b>",
            media=["https://expired.example/photo.jpg"],
            price=PriceResult(4490, 7990, 44, 0, 0, 4990, 4490),
        )

        with self.assertRaises(TelegramAPIError):
            await api.send_draft(123, draft)

        self.assertNotIn("sendMessage", [method for method, _ in api.calls])
        self.assertFalse(api.multipart_calls)


if __name__ == "__main__":
    unittest.main()
