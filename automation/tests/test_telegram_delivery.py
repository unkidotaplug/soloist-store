import unittest

from soloist_agent.product_composite import ProductCompositeError
from soloist_agent.models import Draft, PriceResult
from soloist_agent.telegram_bot import TelegramAPI, TelegramAPIError


class RecordingTelegramAPI(TelegramAPI):
    def __init__(self) -> None:
        super().__init__("test-token", business_connection_id="test-business-connection")
        self.calls: list[tuple[str, dict]] = []
        self.multipart_calls: list[tuple[str, dict, list]] = []

    async def call(self, method: str, payload: dict | None = None):
        self.calls.append((method, payload or {}))
        return {"message_id": 1}

    async def call_multipart(self, method: str, fields: dict, files: list):
        self.multipart_calls.append((method, fields, files))
        return {
            "message_id": 1,
            "rich_message": {
                "blocks": [
                    {"type": "collage", "blocks": [
                        {"type": "photo", "photo": [{"file_id": "small"}, {"file_id": "permanent-file-id"}]}
                    ]}
                ]
            },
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


class LegacyTelegramAPI(RecordingTelegramAPI):
    def __init__(self) -> None:
        super().__init__()
        self.business_connection_id = None


class TelegramDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_without_business_connection_keeps_legacy_bot_delivery(self) -> None:
        api = LegacyTelegramAPI()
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

        self.assertEqual(api.calls[0][0], "sendPhoto")
        self.assertEqual(api.calls[0][1]["photo"], "already-composited-file-id")
        self.assertFalse(api.multipart_calls)

    async def test_send_draft_has_no_internal_breakdown_or_number(self) -> None:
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

        self.assertEqual([method for method, _, _ in api.multipart_calls], ["sendRichMessage"])
        rich_message = api.multipart_calls[0][1]["rich_message"]
        self.assertIn("<h1>Худи PALY HOLLYWOOD</h1>", rich_message["html"])
        self.assertIn("<details>", rich_message["html"])
        self.assertNotIn("Черновик", str(api.calls))
        self.assertNotIn("#42", str(api.calls))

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
