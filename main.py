from __future__ import annotations

import asyncio
import logging

from aggregators.dexscreener import DexScreener
from core.config import Settings
from core.scanner import Scanner
from exchanges import EXCHANGES

log = logging.getLogger("arb")


def build_scanner(s: Settings, notify) -> Scanner:
    exchanges = {name: EXCHANGES[name]() for name in s.exchanges}
    dex = DexScreener(s.min_dex_liquidity_usd, s.allowed_chains, min_volume_usd=s.min_dex_volume_usd)
    return Scanner(s, exchanges, dex, notify)


async def close(scanner: Scanner) -> None:
    await asyncio.gather(
        *(ex.close() for ex in scanner.exchanges.values()), scanner.dex.close(), return_exceptions=True
    )


async def run_loop(scanner: Scanner, interval: float) -> None:
    backoff = 0.0
    while True:
        try:
            found = await scanner.tick()
            log.info("Проход завершён, сигналов: %d", found)
            backoff = 0.0
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            backoff = min(backoff * 2 or 5.0, 120.0)
            log.error("Ошибка прохода: %s (повтор через %.0f c)", exc, interval + backoff)
        await asyncio.sleep(interval + backoff)


async def run_console(s: Settings) -> None:
    async def notify(text: str) -> None:
        print(f"\n{text}\n", flush=True)

    scanner = build_scanner(s, notify)
    try:
        await run_loop(scanner, s.poll_interval_sec)
    finally:
        await close(scanner)


async def run_telegram(s: Settings) -> None:
    from aiogram import Bot, Dispatcher
    from aiogram.exceptions import TelegramRetryAfter
    from aiogram.filters import Command, CommandStart
    from aiogram.types import Message

    bot = Bot(token=s.telegram_bot_token)
    fixed_chat = s.telegram_chat_id
    # Частая ошибка: в TELEGRAM_CHAT_ID вписан id самого бота (число до двоеточия в токене).
    # Бот не может писать самому себе, поэтому такое значение игнорируем и ждём /start.
    if fixed_chat and fixed_chat == s.telegram_bot_token.split(":")[0]:
        log.error(
            "TELEGRAM_CHAT_ID (%s) — это id самого бота, а не ваш. Игнорирую: напишите боту /start, "
            "он покажет ваш chat id, и впишите его в .env (или оставьте поле пустым).",
            fixed_chat,
        )
        fixed_chat = ""
    chat_id: int | str | None = fixed_chat or None
    task: asyncio.Task | None = None

    async def notify(text: str) -> None:
        if chat_id is None:
            return
        try:
            try:
                await bot.send_message(chat_id, text, disable_web_page_preview=True)
            except TelegramRetryAfter as exc:  # частые сообщения: ждём, сколько просит Telegram
                await asyncio.sleep(exc.retry_after)
                await bot.send_message(chat_id, text, disable_web_page_preview=True)
        except Exception as exc:  # сбой Telegram не должен останавливать сканер
            log.error("Telegram: %s", exc)

    scanner = build_scanner(s, notify)
    dp = Dispatcher()

    def start_loop() -> None:
        nonlocal task
        if task is None or task.done():
            task = asyncio.create_task(run_loop(scanner, s.poll_interval_sec))

    def allowed(m: Message) -> bool:
        return not fixed_chat or str(m.chat.id) == fixed_chat

    @dp.message(CommandStart())
    async def on_start(m: Message) -> None:
        nonlocal chat_id
        if not allowed(m):
            return
        chat_id = m.chat.id
        await m.answer(
            "Сканирую фьючерсы на Bybit и BingX. Когда появится возможность зашортить, "
            "пришлю сообщение по каждой монете на каждом проходе.\n"
            f"Ваш chat id: {m.chat.id}"
        )
        start_loop()

    @dp.message(Command("stop"))
    async def on_stop(m: Message) -> None:
        if allowed(m) and task and not task.done():
            task.cancel()
            await m.answer("Сканер остановлен. /start — запустить снова.")

    if chat_id is not None:  # chat id задан в .env — стартуем сразу
        start_loop()
    try:
        await dp.start_polling(bot)
    finally:
        if task:
            task.cancel()
        await close(scanner)
        await bot.session.close()


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    s = Settings.from_env()
    log.info("Биржи: %s, номинал: %s USDT", ", ".join(s.exchanges), s.volume_usdt)
    await (run_telegram(s) if s.telegram_bot_token else run_console(s))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
