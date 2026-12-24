"""«Табло» в Telegram: в чате всегда одно сообщение со списком возможностей на данный момент.

* набор возможностей поменялся, но новых монет нет → сообщение редактируется на месте;
* появилась новая монета → старое сообщение удаляется и отправляется новое (редактирование
  не даёт уведомления, а новое — даёт).
"""

from __future__ import annotations

import logging

from aiogram.exceptions import TelegramAPIError, TelegramBadRequest

from models import Signal
from utils.format import board_message

log = logging.getLogger(__name__)


class TelegramBoard:
    def __init__(self, bot, chat_id: int | str | None = None) -> None:
        self.bot = bot
        self.chat_id = chat_id
        self._message_id: int | None = None
        self._keys: set[str] = set()
        self._text = ""

    def reset(self) -> None:
        """Забыть прежнее сообщение (например, после смены чата)."""
        self._message_id, self._keys, self._text = None, set(), ""

    async def publish(self, signals: list[Signal]) -> None:
        if self.chat_id is None:
            return
        text = board_message(signals)
        keys = {s.key for s in signals}
        try:
            if self._message_id is None or keys - self._keys:
                await self._send_new(text)
            elif text != self._text:
                await self.bot.edit_message_text(
                    text, chat_id=self.chat_id, message_id=self._message_id, disable_web_page_preview=True
                )
        except TelegramBadRequest as exc:
            if "not modified" in str(exc):
                pass
            else:  # сообщение удалено вручную или не редактируется — пришлём заново
                log.warning("Telegram: %s — отправлю табло заново", exc)
                self._message_id = None
                return
        except TelegramAPIError as exc:
            log.error("Telegram: %s", exc)
            return
        self._keys, self._text = keys, text

    async def _send_new(self, text: str) -> None:
        old = self._message_id
        msg = await self.bot.send_message(self.chat_id, text, disable_web_page_preview=True)
        self._message_id = msg.message_id
        if old is not None:
            try:
                await self.bot.delete_message(self.chat_id, old)
            except TelegramAPIError:
                pass  # старое сообщение уже удалено или слишком старое — не страшно
