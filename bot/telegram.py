"""Minimal Telegram Bot API client: the handful of methods the bot uses.

No library (python-telegram-bot, aiogram): a few HTTPS calls, readable in
one file, consistent with the framework-free stance of the project
(ADR-005). The token is part of every URL, so URLs are never logged and
errors carry only the method name and Telegram's description.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger(__name__)
# httpx logs every request URL at INFO ("HTTP Request: POST https://...bot<token>/..."):
# kept at WARNING so the token never reaches a log file.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

API = "https://api.telegram.org"
MIME = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg"}


class TelegramError(RuntimeError):
    """Telegram refused a call (ok=false) or could not be reached."""


class TelegramClient:
    def __init__(self, token: str, http: httpx.Client | None = None) -> None:
        if not token:
            raise ValueError("TELEGRAM_BOT_TOKEN manquant (.env)")
        self._base = f"{API}/bot{token}"
        # Long polling holds the request up to `timeout` seconds: the HTTP
        # timeout must exceed it.
        self._http = http or httpx.Client(timeout=httpx.Timeout(10.0, read=60.0))

    def call(self, method: str, files: dict[str, tuple[str, bytes, str]] | None = None, **params: Any) -> Any:
        data = {k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in params.items() if v is not None}
        try:
            response = self._http.post(f"{self._base}/{method}", data=data, files=files)
        except httpx.HTTPError as exc:
            # str(exc) may contain the URL, hence the token: only the type.
            raise TelegramError(f"{method} : Telegram injoignable ({type(exc).__name__})") from None
        try:
            body = response.json()
        except ValueError:
            raise TelegramError(f"{method} : réponse illisible (HTTP {response.status_code})") from None
        if not body.get("ok"):
            raise TelegramError(f"{method} : {body.get('error_code')} {body.get('description')}")
        return body["result"]

    def get_updates(self, offset: int | None, timeout: int = 30) -> list[dict]:
        return self.call("getUpdates", offset=offset, timeout=timeout,
                         allowed_updates=["message", "callback_query"])

    def send_message(self, chat_id: int, text: str, reply_markup: dict | None = None) -> dict:
        return self.call("sendMessage", chat_id=chat_id, text=text, parse_mode="HTML",
                         disable_web_page_preview=True, reply_markup=reply_markup)

    def send_documents(self, chat_id: int, paths: list[Path]) -> list[dict]:
        """Files as documents (no compression: a full-page capture stays
        readable). One file: sendDocument; 2 to 10: one album."""
        files = {f"f{i}": (p.name, p.read_bytes(), MIME.get(p.suffix.lower(), "application/octet-stream"))
                 for i, p in enumerate(paths)}
        if len(paths) == 1:
            return [self.call("sendDocument", files={"document": files["f0"]}, chat_id=chat_id)]
        media = [{"type": "document", "media": f"attach://f{i}"} for i in range(len(paths))]
        return self.call("sendMediaGroup", files=files, chat_id=chat_id, media=media)

    def edit_message(self, chat_id: int, message_id: int, text: str, reply_markup: dict | None = None) -> dict:
        return self.call("editMessageText", chat_id=chat_id, message_id=message_id, text=text, parse_mode="HTML",
                         disable_web_page_preview=True, reply_markup=reply_markup)

    def edit_markup(self, chat_id: int, message_id: int, reply_markup: dict | None) -> dict:
        return self.call("editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
                         reply_markup=reply_markup or {"inline_keyboard": []})

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        self.call("answerCallbackQuery", callback_query_id=callback_id, text=text)
