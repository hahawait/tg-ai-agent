import os
from contextlib import asynccontextmanager

from mcp.server.fastmcp import Context, FastMCP
from telethon import TelegramClient, errors, functions, types, utils

from .config import MODE, SESSION, telegram_credentials


DEMO = {
    "demo:dev": {
        "title": "Инженерный чат",
        "post": "Что помогло сократить время ревью в команде?",
        "replies": ["Мы стали прикладывать скриншоты к изменениям в интерфейсе.",
                    "Мне больше всего помогают небольшие PR с описанием того, что проверить."],
        "example": "А вы договорились о каком-то ориентире по размеру PR или просто делите по смыслу?",
    },
    "demo:coffee": {
        "title": "Пост про кофейни",
        "post": "Ищем тихие места, где можно посидеть с ноутбуком в выходные.",
        "replies": ["У библиотеки открылась небольшая кофейня. Утром там тихо."],
        "example": "А в выходные там тоже спокойно утром? Звучит как хороший вариант.",
    },
    "demo:city": {
        "title": "Городское обсуждение",
        "post": "В субботу волонтёры убирают берег. Сбор у входа в парк.",
        "replies": ["Перчатки выдадут на месте, с собой лучше взять воду."],
        "example": "Класс, что перчатки будут на месте. А к какому времени лучше прийти?",
    },
}


@asynccontextmanager
async def lifespan(_server):
    if MODE == "demo":
        yield None
        return
    os.umask(0o077)
    if not SESSION.with_suffix(".session").is_file():
        raise RuntimeError("Сначала выполни вход в Telegram через agent.login.")
    client = TelegramClient(str(SESSION), *telegram_credentials(), flood_sleep_threshold=0)
    await client.connect()
    try:
        me = await client.get_me()
        if not me or me.bot:
            raise RuntimeError("Нужна действующая сессия личного аккаунта Telegram.")
        yield client
    finally:
        await client.disconnect()


server = FastMCP("personal-telegram", lifespan=lifespan)


async def chat_entity(client, ref: str):
    lookup = int(ref) if ref.lstrip("-").isdecimal() else ref
    try:
        entity = await client.get_entity(lookup)
    except ValueError:
        if not isinstance(lookup, int):
            raise
        await client.get_dialogs()
        entity = await client.get_entity(lookup)
    if not isinstance(entity, (types.Chat, types.Channel)):
        raise ValueError("Поддерживаются только группы и каналы.")
    if isinstance(entity, types.Channel) and entity.left:
        raise ValueError("Сначала открой и подключи чат в обычном клиенте Telegram.")
    return entity


def message_link(entity, message_id: int) -> str:
    if entity.username:
        return f"https://t.me/{entity.username}/{message_id}"
    return f"https://t.me/c/{entity.id}/{message_id}"


@server.tool()
async def read_context(ref: str, ctx: Context) -> dict:
    """Get recent text context from one configured group or channel."""
    client = ctx.request_context.lifespan_context
    if MODE == "demo":
        return {**DEMO[ref], "target": "demo", "message_id": 1, "url": ""}
    try:
        return await read_live_context(client, ref)
    except errors.FloodWaitError as error:
        return {"retry_after": error.seconds}


async def read_live_context(client, ref: str) -> dict:
    entity = await chat_entity(client, ref)
    recent = [message async for message in client.iter_messages(entity, limit=8)
              if isinstance(message, types.Message) and message.message]
    if not recent:
        raise ValueError("В последних сообщениях нет текста.")
    latest = recent[0]
    target = utils.get_peer_id(entity)
    url = message_link(entity, latest.id) if isinstance(entity, types.Channel) else ""
    source = {"title": entity.title, "post": latest.message[:1800], "source_url": url}
    if isinstance(entity, types.Channel) and entity.broadcast:
        if not latest.replies or not latest.replies.comments:
            return {**source, "unavailable_reason": "У поста отключены комментарии."}
        discussion = await client(functions.messages.GetDiscussionMessageRequest(entity, latest.id))
        root = next((message for message in reversed(discussion.messages)
                     if isinstance(message, types.Message) and isinstance(message.peer_id, types.PeerChannel)
                     and message.peer_id.channel_id != entity.id), None)
        if root is None:
            return {**source, "unavailable_reason": "Telegram не вернул связанное обсуждение поста."}
        thread_entity = await client.get_entity(root.peer_id)
        comments = [message async for message in client.iter_messages(entity, limit=6, reply_to=latest.id)
                    if message.message]
        reply_to = comments[0].id if comments else root.id
        return {
            **source,
            "replies": [message.message[:600] for message in reversed(comments)],
            "has_discussion_thread": True, "channel_target": str(target), "channel_post_id": latest.id,
            "target": str(utils.get_peer_id(thread_entity)), "message_id": reply_to,
            "url": f"{url}?comment={reply_to}" if comments else url,
            "reaction_url": url, "reaction_target": str(target), "reaction_id": latest.id,
        }
    return {
        **source,
        "replies": [message.message[:600] for message in reversed(recent[1:])],
        "target": str(target), "message_id": latest.id, "url": url,
    }


@server.tool()
async def publish(target: str, message_id: int, kind: str, text: str, ctx: Context,
                  as_comment: bool = False) -> dict:
    """Publish the exact approved reply or standard emoji reaction."""
    if kind not in {"reply", "react"} or not text.strip():
        raise ValueError("Неподдерживаемое действие.")
    if as_comment and kind != "reply":
        raise ValueError("Комментарий под постом должен быть текстовым ответом.")
    if kind == "react" and text not in {"👍", "👏", "❤️"}:
        raise ValueError("Эта реакция не поддерживается.")
    if MODE == "demo":
        return {"ok": True, "message_id": message_id}
    client = ctx.request_context.lifespan_context
    try:
        return await publish_live(client, target, message_id, kind, text, as_comment=as_comment)
    except (errors.FloodWaitError, errors.SlowModeWaitError) as error:
        return {"retry_after": error.seconds}
    except errors.ChatGuestSendForbiddenError:
        return {"rejected": "Telegram требует вступить в группу обсуждений, чтобы комментировать."}
    except (errors.ChatWriteForbiddenError, errors.UserBannedInChannelError, errors.ChannelPrivateError):
        return {"rejected": "Telegram запретил этому аккаунту писать в указанной ветке."}
    except (errors.MessageIdInvalidError, ValueError) as error:
        return {"rejected": str(error)}


async def publish_live(client, target: str, message_id: int, kind: str, text: str,
                       *, as_comment: bool = False) -> dict:
    entity = await chat_entity(client, target)
    anchor = await client.get_messages(entity, ids=message_id)
    if not anchor:
        raise ValueError("Исходное сообщение больше недоступно.")
    if as_comment:
        if not isinstance(entity, types.Channel) or not entity.broadcast:
            raise ValueError("Исходный пост должен находиться в канале.")
        if not anchor.replies or not anchor.replies.comments:
            raise ValueError("У этого поста отключены комментарии.")
        result = await client.send_message(entity, text, comment_to=message_id, parse_mode=None)
        return {"ok": True, "message_id": result.id,
                "published_url": f"{message_link(entity, message_id)}?comment={result.id}"}
    if kind == "reply":
        result = await client.send_message(entity, text, reply_to=message_id, parse_mode=None)
        return {"ok": True, "message_id": result.id,
                "published_url": message_link(entity, result.id) if isinstance(entity, types.Channel) else ""}
    await client(functions.messages.SendReactionRequest(
        peer=entity, msg_id=message_id, reaction=[types.ReactionEmoji(emoticon=text)],
    ))
    return {"ok": True, "message_id": message_id}


if __name__ == "__main__":
    server.run(transport="stdio")
