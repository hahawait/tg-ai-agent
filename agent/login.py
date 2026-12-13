import asyncio
import os

from telethon import TelegramClient

from .config import DATA, SESSION, telegram_credentials


async def login() -> None:
    os.umask(0o077)
    DATA.mkdir(parents=True, exist_ok=True)
    async with TelegramClient(str(SESSION), *telegram_credentials()) as client:
        me = await client.get_me()
        if not me or me.bot:
            raise RuntimeError("Войди с помощью номера телефона личного аккаунта.")
        print(f"Пользовательская сессия сохранена. ID аккаунта: {me.id}")


if __name__ == "__main__":
    asyncio.run(login())
