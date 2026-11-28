from __future__ import annotations

import asyncio
import json
import mimetypes
import sys
import uuid
from contextlib import suppress
from html import escape
from pathlib import Path
from typing import Any

from .config import Settings
from .database import Database
from .http import HttpError, request
from .models import Draft
from .pipeline import ProductPipeline, ScanResult
from .posts import render_rich_post
from .product_composite import ProductCompositeError, compose_product_photo
from .sources.taobao_browser import TaobaoBrowserSource
from .sources.telegram_channel import parse_channel_html


class TelegramAPIError(RuntimeError):
    pass


class TelegramAPI:
    def __init__(
        self,
        token: str,
        product_background_path: Path | None = None,
    ) -> None:
        self.base_url = f"https://api.telegram.org/bot{token}"
        self.product_background_path = product_background_path or Path(__file__).resolve().parents[2] / "assets" / "soloist-background.jpg"

    async def call(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        body = payload or {}
        timeout = int(body.get("timeout", 0)) + 15
        response = await request(
            f"{self.base_url}/{method}",
            method="POST",
            json_body=body,
            timeout=max(30, timeout),
        )
        data = response.json()
        if not data.get("ok"):
            raise TelegramAPIError(str(data.get("description") or data))
        return data.get("result")

    async def send_message(
        self,
        chat_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str = "HTML",
    ) -> Any:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": True,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        return await self.call("sendMessage", payload)

    async def call_multipart(
        self,
        method: str,
        fields: dict[str, Any],
        files: list[tuple[str, str, str, bytes]],
    ) -> Any:
        boundary = f"soloist-{uuid.uuid4().hex}"
        body = bytearray()
        for name, value in fields.items():
            if isinstance(value, (dict, list)):
                value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            body.extend(f"--{boundary}\r\n".encode())
            body.extend(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
            body.extend(str(value).encode("utf-8"))
            body.extend(b"\r\n")
        for field_name, filename, content_type, content in files:
            body.extend(f"--{boundary}\r\n".encode())
            body.extend(
                f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode()
            )
            body.extend(f"Content-Type: {content_type}\r\n\r\n".encode())
            body.extend(content)
            body.extend(b"\r\n")
        body.extend(f"--{boundary}--\r\n".encode())
        response = await request(
            f"{self.base_url}/{method}",
            method="POST",
            raw_body=bytes(body),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            timeout=90,
        )
        data = response.json()
        if not data.get("ok"):
            raise TelegramAPIError(str(data.get("description") or data))
        return data.get("result")

    @staticmethod
    def _file_ids(result: Any) -> list[str]:
        messages = result if isinstance(result, list) else [result]
        file_ids: list[str] = []

        def collect_rich_media(blocks: Any) -> None:
            if not isinstance(blocks, list):
                return
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                for kind in ("photo", "video"):
                    value = block.get(kind)
                    if isinstance(value, dict):
                        file_id = str(value.get("file_id") or "")
                        if file_id:
                            file_ids.append(file_id)
                    elif isinstance(value, list) and value and isinstance(value[-1], dict):
                        file_id = str(value[-1].get("file_id") or "")
                        if file_id:
                            file_ids.append(file_id)
                collect_rich_media(block.get("blocks"))

        for message in messages:
            if not isinstance(message, dict):
                continue
            photos = message.get("photo") or []
            if isinstance(photos, list) and photos and isinstance(photos[-1], dict):
                file_id = str(photos[-1].get("file_id") or "")
                if file_id:
                    file_ids.append(file_id)
            video = message.get("video") or {}
            if isinstance(video, dict) and video.get("file_id"):
                file_ids.append(str(video["file_id"]))
            rich_message = message.get("rich_message") or {}
            if isinstance(rich_message, dict):
                collect_rich_media(rich_message.get("blocks"))
        return file_ids

    async def _file_url(self, reference: str) -> tuple[str, str]:
        file_info = await self.call("getFile", {"file_id": reference})
        file_path = str(file_info.get("file_path") or "")
        if not file_path:
            raise TelegramAPIError("Telegram did not return a media path")
        token = self.base_url.rsplit("/bot", 1)[1]
        return f"https://api.telegram.org/file/bot{token}/{file_path}", file_path

    async def _send_media_references(self, chat_id: int, draft: Draft, media: list[str]) -> Any:
        typed: list[tuple[str, str]] = []
        for reference in media:
            if reference.startswith(("http://", "https://")):
                file_name = Path(reference.split("?", 1)[0]).name
                media_type = "video" if (mimetypes.guess_type(file_name)[0] or "").startswith("video/") else "photo"
            else:
                _, file_path = await self._file_url(reference)
                media_type = "video" if Path(file_path).suffix.lower() in {".mp4", ".mov", ".m4v", ".webm"} else "photo"
            typed.append((reference, media_type))
        rich_message = render_rich_post(draft.title, draft.post_html, typed)
        return await self.call("sendRichMessage", {"chat_id": chat_id, "rich_message": rich_message})

    async def _refresh_media(self, draft: Draft) -> list[str]:
        if draft.source != "telegram" or ":" not in draft.external_id:
            return []
        channel, message_id = draft.external_id.rsplit(":", 1)
        if not message_id.isdigit():
            return []
        response = await request(
            f"https://t.me/s/{channel}?before={int(message_id) + 1}",
            timeout=45,
        )
        for candidate in parse_channel_html(response.text(), channel, 30):
            if candidate.external_id == draft.external_id:
                return candidate.media[:10]
        return []

    async def send_draft(self, chat_id: int, draft: Draft) -> list[str]:
        media = draft.media[:10]
        if not media:
            rich_message = render_rich_post(draft.title, draft.post_html, [])
            result = await self.call("sendRichMessage", {"chat_id": chat_id, "rich_message": rich_message})
            return self._file_ids(result)
        if draft.media_composited:
            return self._file_ids(await self._send_media_references(chat_id, draft, media))
        try:
            files = await self._composite_media(media)
        except (HttpError, TelegramAPIError, ProductCompositeError) as exc:
            refreshed = await self._refresh_media(draft)
            if not refreshed:
                raise TelegramAPIError(f"Product photo composition failed: {exc}") from exc
            files = await self._composite_media(refreshed)
        return await self._upload_rich_message(chat_id, draft, files)

    async def _upload_rich_message(
        self, chat_id: int, draft: Draft, files: list[tuple[str, str, str, bytes]]
    ) -> list[str]:
        media_refs: list[tuple[str, str]] = []
        for field, filename, content_type, _ in files:
            is_video = content_type.startswith("video/") or (mimetypes.guess_type(filename)[0] or "").startswith("video/")
            media_refs.append((f"attach://{field}", "video" if is_video else "photo"))
        rich_message = render_rich_post(draft.title, draft.post_html, media_refs)
        result = await self.call_multipart(
            "sendRichMessage",
            {"chat_id": chat_id, "rich_message": rich_message},
            files,
        )
        return self._file_ids(result)

    async def _composite_media(self, media: list[str]) -> list[tuple[str, str, str, bytes]]:
        if not self.product_background_path.is_file():
            raise ProductCompositeError(f"Background not found: {self.product_background_path}")
        files = []
        for index, reference in enumerate(media[:10]):
            if reference.startswith(("http://", "https://")):
                response = await request(reference, timeout=45)
                source_bytes = response.body
                content_type = response.headers.get("content-type", "image/jpeg").split(";", 1)[0]
                source_name = Path(reference.split("?", 1)[0]).name or f"media{index}"
            else:
                file_url, file_path = await self._file_url(reference)
                response = await request(file_url, timeout=45)
                source_bytes = response.body
                source_name = Path(file_path).name
                content_type = response.headers.get("content-type", mimetypes.guess_type(source_name)[0] or "image/jpeg").split(";", 1)[0]
            if content_type.startswith("video/") or mimetypes.guess_type(source_name)[0] and mimetypes.guess_type(source_name)[0].startswith("video/"):
                files.append((f"video{index}", source_name, content_type, source_bytes))
                continue
            composite = await asyncio.to_thread(compose_product_photo, source_bytes, self.product_background_path)
            files.append((f"photo{index}", f"photo{index}.jpg", "image/jpeg", composite))
        if not files:
            raise TelegramAPIError("No product photos to compose")
        return files

    async def _upload_composite(self, chat_id: int, draft: Draft, files: list[tuple[str, str, str, bytes]]) -> list[str]:
        if len(files) == 1:
            field, filename, content_type, _ = files[0]
            video = content_type.startswith("video/") or (mimetypes.guess_type(filename)[0] or "").startswith("video/")
            method, media_field = ("sendVideo", "video") if video else ("sendPhoto", "photo")
            result = await self.call_multipart(
                method,
                {"chat_id": chat_id, media_field: f"attach://{field}", "caption": draft.post_html, "parse_mode": "HTML"},
                files,
            )
        else:
            album = []
            for index, (field, filename, content_type, _) in enumerate(files):
                video = content_type.startswith("video/") or (mimetypes.guess_type(filename)[0] or "").startswith("video/")
                item = {"type": "video" if video else "photo", "media": f"attach://{field}"}
                if index == 0:
                    item.update({"caption": draft.post_html, "parse_mode": "HTML"})
                album.append(item)
            result = await self.call_multipart("sendMediaGroup", {"chat_id": chat_id, "media": album}, files)
        return self._file_ids(result)

    async def _upload_media(self, chat_id: int, draft: Draft, media: list[str]) -> Any:
        files: list[tuple[str, str, str, bytes]] = []
        for index, url in enumerate(media):
            try:
                response = await request(url, timeout=45)
            except HttpError:
                continue
            content_type = response.headers.get("content-type", "image/jpeg").split(";", 1)[0]
            if not content_type.startswith("image/"):
                continue
            extension = mimetypes.guess_extension(content_type) or ".jpg"
            files.append((f"photo{index}", f"photo{index}{extension}", content_type, response.body))
        if not files:
            raise TelegramAPIError("No downloadable images")
        if len(files) == 1:
            field_name = files[0][0]
            return await self.call_multipart(
                "sendPhoto",
                {
                    "chat_id": chat_id,
                    "photo": f"attach://{field_name}",
                    "caption": draft.post_html,
                    "parse_mode": "HTML",
                },
                files,
            )
        album: list[dict[str, str]] = []
        for index, (field_name, _, _, _) in enumerate(files):
            item = {"type": "photo", "media": f"attach://{field_name}"}
            if index == 0:
                item.update({"caption": draft.post_html, "parse_mode": "HTML"})
            album.append(item)
        return await self.call_multipart(
            "sendMediaGroup",
            {"chat_id": chat_id, "media": album},
            files,
        )


class SoloistBot:
    def __init__(self, settings: Settings, database: Database, pipeline: ProductPipeline) -> None:
        self.settings = settings
        self.database = database
        self.pipeline = pipeline
        self.offset = 0
        self.scan_lock = asyncio.Lock()
        self.taobao_login_task: asyncio.Task[None] | None = None

    async def run(self) -> None:
        api = TelegramAPI(
            self.settings.telegram_bot_token,
            self.settings.product_background_path,
        )
        scheduler = asyncio.create_task(self._scheduler(api))
        try:
            await self._poll(api)
        finally:
            scheduler.cancel()
            with suppress(asyncio.CancelledError):
                await scheduler

    async def _poll(self, api: TelegramAPI) -> None:
        while True:
            try:
                updates = await api.call(
                    "getUpdates",
                    {
                        "offset": self.offset,
                        "timeout": 25,
                        "allowed_updates": ["message", "callback_query"],
                    },
                )
                for update in updates:
                    self.offset = max(self.offset, int(update["update_id"]) + 1)
                    await self._handle_update(api, update)
            except (HttpError, asyncio.TimeoutError, TelegramAPIError):
                await asyncio.sleep(3)

    async def _scheduler(self, api: TelegramAPI) -> None:
        while True:
            await asyncio.sleep(max(60, self.settings.scan_interval_minutes * 60))
            if self.settings.telegram_admin_id:
                await self._deliver(api, self.database.pending(limit=20, undelivered_only=True))
                await self._scan_and_deliver(api, notify=False)

    async def _handle_update(self, api: TelegramAPI, update: dict[str, Any]) -> None:
        if "message" in update:
            await self._handle_message(api, update["message"])
        elif "callback_query" in update:
            await self._handle_callback(api, update["callback_query"])

    async def _handle_message(self, api: TelegramAPI, message: dict[str, Any]) -> None:
        chat_id = int(message.get("chat", {}).get("id", 0))
        user_id = int(message.get("from", {}).get("id", 0))
        text = str(message.get("text") or "").strip()
        if not text:
            return
        command = text.split(maxsplit=1)[0].split("@", 1)[0].lower()

        if command in {"/start", "/whoami"}:
            if not self.settings.telegram_admin_id:
                await api.send_message(
                    chat_id,
                    f"Твой Telegram ID: <code>{user_id}</code>\n"
                    "Запиши его в <code>TELEGRAM_ADMIN_ID</code> и перезапусти агента.",
                )
            elif self._authorized(user_id):
                await api.send_message(chat_id, self._help_text())
            return
        if not self._authorized(user_id):
            return
        if command == "/help":
            await api.send_message(chat_id, self._help_text())
        elif command == "/scan":
            await api.send_message(chat_id, "Сканирую источники…")
            await self._scan_and_deliver(api, notify=True)
        elif command == "/queue":
            counts = self.database.counts()
            await api.send_message(
                chat_id,
                "Очередь:\n"
                f"Ожидают: <b>{counts['pending']}</b>\n"
                f"Готовы: <b>{counts['approved']}</b>\n"
                f"Пропущены: <b>{counts['rejected']}</b>",
            )
        elif command == "/pending":
            await self._deliver(api, self.database.pending(limit=10, undelivered_only=False))

    async def _handle_callback(self, api: TelegramAPI, query: dict[str, Any]) -> None:
        user_id = int(query.get("from", {}).get("id", 0))
        query_id = str(query.get("id") or "")
        if not self._authorized(user_id):
            await api.call("answerCallbackQuery", {"callback_query_id": query_id, "text": "Нет доступа"})
            return
        data = str(query.get("data") or "")
        action, _, raw_id = data.partition(":")
        if not raw_id.isdigit() or action not in {"approve", "reject"}:
            return
        draft_id = int(raw_id)
        status = "approved" if action == "approve" else "rejected"
        changed = self.database.set_status(draft_id, status)
        label = "Готово ✅" if status == "approved" else "Пропущено 🗑"
        await api.call(
            "answerCallbackQuery",
            {"callback_query_id": query_id, "text": label if changed else "Черновик не найден"},
        )
        message = query.get("message", {})
        if message.get("chat", {}).get("id") and message.get("message_id"):
            await api.call(
                "editMessageReplyMarkup",
                {
                    "chat_id": message["chat"]["id"],
                    "message_id": message["message_id"],
                    "reply_markup": {"inline_keyboard": []},
                },
            )

    async def _scan_and_deliver(self, api: TelegramAPI, notify: bool) -> ScanResult:
        if self.scan_lock.locked():
            if notify:
                await api.send_message(self.settings.telegram_admin_id, "Сканирование уже идет.")
            return ScanResult()
        async with self.scan_lock:
            result = await self.pipeline.scan()
            await self._deliver(api, result.drafts)
        if not notify:
            print(
                "scheduled scan: "
                f"fetched={result.fetched} drafts={len(result.drafts)} "
                f"seen={result.skipped_seen} rejected={result.rejected} "
                f"errors={len(result.errors)}",
                flush=True,
            )
        if notify:
            text = (
                f"Готово. Найдено: {result.fetched}; новых черновиков: {len(result.drafts)}; "
                f"дублей: {result.skipped_seen}; отсеяно: {result.rejected}."
            )
            if result.errors:
                text += "\nОшибки источников:\n" + "\n".join(result.errors)
            await api.send_message(self.settings.telegram_admin_id, text)
        return result

    async def _deliver(self, api: TelegramAPI, drafts: list[Draft]) -> None:
        recipient_ids = self.settings.telegram_recipient_ids or [self.settings.telegram_admin_id]
        recipient_ids = [chat_id for chat_id in recipient_ids if chat_id]
        if not recipient_ids:
            return
        for draft in drafts:
            delivered = True
            try:
                for chat_id in recipient_ids:
                    reusable_media = await api.send_draft(chat_id, draft)
                    if reusable_media:
                        self.database.update_media(draft.id, reusable_media)
            except (HttpError, TelegramAPIError) as exc:
                print(f"delivery failed for draft {draft.id}: {exc}", file=sys.stderr, flush=True)
                delivered = False
            if delivered:
                self.database.mark_delivered(draft.id)

    async def _scan_taobao_and_deliver(self, api: TelegramAPI) -> None:
        if self.scan_lock.locked():
            await api.send_message(self.settings.telegram_admin_id, "Сканирование уже идет.")
            return
        async with self.scan_lock:
            result = await self.pipeline.scan_taobao()
            await self._deliver(api, result.drafts)
        text = (
            f"Taobao: найдено {result.fetched}; новых черновиков: {len(result.drafts)}; "
            f"дублей: {result.skipped_seen}; отсеяно: {result.rejected}."
        )
        if result.errors:
            text += "\nОшибки:\n" + "\n".join(result.errors)
        await api.send_message(self.settings.telegram_admin_id, text)

    async def _start_taobao_login(self, api: TelegramAPI, chat_id: int) -> None:
        if self.taobao_login_task and not self.taobao_login_task.done():
            await api.send_message(chat_id, "Окно авторизации Taobao уже открыто.")
            return
        await api.send_message(
            chat_id,
            "Открываю постоянное окно Google Chrome для Taobao. Войди в аккаунт и затем просто сверни окно — "
            "не закрывай его, пока нужен автоматический сбор.",
        )
        self.taobao_login_task = asyncio.create_task(self._run_taobao_login(api, chat_id))

    async def _run_taobao_login(self, api: TelegramAPI, chat_id: int) -> None:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "soloist_agent",
            "taobao-login",
            cwd=str(self.settings.project_dir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()
        if process.returncode == 0:
            await api.send_message(
                chat_id,
                "Окно Taobao открыто ✅\nВойди в аккаунт, не закрывай окно и отправь /taobao_test для проверки поиска.",
            )
            return
        detail = (stderr or stdout).decode("utf-8", errors="replace").strip()
        if detail:
            detail = f"\n<code>{escape(detail[-1200:])}</code>"
        await api.send_message(
            chat_id,
            "Окно Taobao не открылось. Запусти /taobao_login ещё раз."
            + detail,
        )

    async def _taobao_status(self, api: TelegramAPI, chat_id: int) -> None:
        await api.send_message(chat_id, "Проверяю сессию Taobao…")
        try:
            status = await TaobaoBrowserSource(self.settings).status()
        except Exception as exc:
            await api.send_message(chat_id, f"Taobao недоступен: {escape(str(exc))}")
            return
        suffix = f" Найдено карточек в тесте: {status.products_visible}." if status.authenticated else ""
        await api.send_message(chat_id, escape(status.message + suffix))

    async def _taobao_test(self, api: TelegramAPI, chat_id: int, keyword: str) -> None:
        keyword = keyword or (self.settings.keywords[0] if self.settings.keywords else "Rick Owens")
        await api.send_message(chat_id, f"Ищу в Taobao: <b>{escape(keyword)}</b>…")
        try:
            products = await TaobaoBrowserSource(self.settings).search(keyword, limit=5)
        except Exception as exc:
            await api.send_message(chat_id, f"Тест Taobao не прошёл: {escape(str(exc))}")
            return
        lines = [f"Taobao работает ✅ Найдено: <b>{len(products)}</b>"]
        for product in products:
            lines.append(
                f"\n• <b>{escape(product.title[:160])}</b>\n"
                f"{product.price} ¥ · <a href=\"{escape(product.source_url, quote=True)}\">открыть</a>"
            )
        await api.send_message(chat_id, "".join(lines))

    def _authorized(self, user_id: int) -> bool:
        return bool(self.settings.telegram_admin_id and user_id == self.settings.telegram_admin_id)

    @staticmethod
    def _help_text() -> str:
        return (
            "SOLOIST product agent\n\n"
            "/scan — проверить источники сейчас\n"
            "/queue — статистика очереди\n"
            "/pending — повторно прислать ожидающие посты\n"
            "/whoami — показать Telegram ID"
        )
