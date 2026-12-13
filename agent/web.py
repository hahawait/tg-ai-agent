import asyncio
import re
import uuid
from typing import Literal
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command
from pydantic import BaseModel, Field

from .config import DATA, MODE
from .storage import Store
from .workflow import build_graph, telegram_tools


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.store = Store()
    app.state.lock = asyncio.Lock()
    async with (telegram_tools() as telegram,
                AsyncSqliteSaver.from_conn_string(str(DATA / f"{MODE}-runs.sqlite3")) as saver):
        app.state.graph = build_graph(app.state.store, telegram, saver)
        yield


app = FastAPI(title="Агент для Telegram", lifespan=lifespan, docs_url=None, redoc_url=None,
              openapi_url=None)


@app.middleware("http")
async def local_requests(request: Request, call_next):
    if request.url.hostname not in {"127.0.0.1", "localhost", "::1"}:
        return JSONResponse({"detail": "Интерфейс доступен только локально."}, status_code=403)
    if request.method not in {"GET", "HEAD"}:
        origin = request.headers.get("origin")
        if origin and urlparse(origin).netloc != request.headers.get("host"):
            return JSONResponse({"detail": "Запрос отклонён."}, status_code=403)
    return await call_next(request)


class ChatInput(BaseModel):
    ref: str = Field(min_length=1, max_length=150)
    label: str = Field(min_length=1, max_length=100)
    style: str = Field(default="", max_length=400)
    behavior: Literal["general", "giveaway"] = "general"
    allowed: bool = False


class StartInput(BaseModel):
    limit: int = Field(default=3, ge=1, le=3)


class ReviewInput(BaseModel):
    id: str
    action: Literal["approve", "skip", "stop"]
    text: str = Field(default="", max_length=500)


def thread(run_id: str) -> dict:
    return {"configurable": {"thread_id": run_id}}


async def snapshot():
    run_id = app.state.store.current()
    return await app.state.graph.aget_state(thread(run_id)) if run_id else None


def public_state(state) -> dict:
    values = state.values if state else {}
    waiting = bool(state and state.interrupts)
    return {
        "mode": MODE, "chats": app.state.store.chats(),
        "run": {
            "status": "awaiting" if waiting else "interrupted" if state and state.next else
                      "complete" if values else "idle",
            "draft": values.get("draft") if waiting else None,
            "events": values.get("events", []),
            "visited": len(values.get("visited", [])),
            "limit": values.get("limit", 0),
        },
        "cooldown": app.state.store.cooldown(),
    }


@app.get("/")
async def home():
    return FileResponse(Path(__file__).with_name("index.html"))


@app.get("/api/state")
async def state():
    return public_state(await snapshot())


def normalize_ref(value: str) -> str:
    ref = value.strip()
    if ref.lower().startswith("https://t.me/"):
        path = urlparse(ref).path.strip("/")
        private = re.fullmatch(r"c/([1-9][0-9]{0,15})(?:/[0-9]+){0,2}", path)
        if private:
            return str(-1_000_000_000_000 - int(private[1]))
        public = re.fullmatch(r"([A-Za-z][A-Za-z0-9_]{3,})(?:/[0-9]+){0,2}", path)
        if public:
            return "@" + public[1].lower()
    if re.fullmatch(r"@?[A-Za-z][A-Za-z0-9_]{3,}", ref):
        return "@" + ref.lstrip("@").lower()
    if re.fullmatch(r"-[1-9][0-9]{0,17}", ref):
        return ref
    raise HTTPException(422, "Укажи @username, ссылку t.me или отрицательный ID.")


@app.post("/api/chats")
async def add_chat(chat: ChatInput):
    if MODE != "live":
        raise HTTPException(400, "В демо уже настроены тестовые чаты.")
    if not chat.allowed:
        raise HTTPException(422, "Подтверди разрешение на обработку контекста.")
    ref = normalize_ref(chat.ref)
    async with app.state.lock:
        current = await snapshot()
        if current and current.next:
            raise HTTPException(409, "Сначала закончи текущий проход.")
        app.state.store.add_chat(ref, chat.label.strip() or ref, chat.style.strip(), chat.behavior)
        return public_state(current)


@app.delete("/api/chats/{chat_id}")
async def remove_chat(chat_id: int):
    async with app.state.lock:
        current = await snapshot()
        if current and current.next:
            raise HTTPException(409, "Сначала закончи текущий проход.")
        app.state.store.remove_chat(chat_id)
        return public_state(current)


@app.post("/api/run")
async def start(data: StartInput):
    async with app.state.lock:
        current = await snapshot()
        if current and current.interrupts:
            raise HTTPException(409, "Заверши текущий черновик перед новым проходом.")
        if delay := app.state.store.telegram_wait():
            raise HTTPException(429, f"Telegram просит подождать ещё {delay} сек.")
        if not app.state.store.chats():
            raise HTTPException(422, "Добавь хотя бы один чат.")
        run_id = uuid.uuid4().hex
        app.state.store.set_current(run_id)
        await app.state.graph.ainvoke({"limit": data.limit, "visited": [], "events": []}, thread(run_id))
        return public_state(await snapshot())


@app.post("/api/review")
async def review(data: ReviewInput):
    async with app.state.lock:
        current = await snapshot()
        draft = current.values.get("draft") if current and current.interrupts else None
        if not draft or data.id != draft["id"]:
            raise HTTPException(409, "Этот черновик уже обработан или устарел.")
        text = data.text.strip()
        if data.action == "approve":
            if not text or (draft["kind"] == "react" and text != draft["text"]):
                raise HTTPException(422, "Укажи текст ответа или подтверди предложенную реакцию.")
            delay = app.state.store.cooldown()
            if delay:
                raise HTTPException(429, f"До следующей отправки осталось {delay} сек.")
        await app.state.graph.ainvoke(
            Command(resume={"id": data.id, "action": data.action, "text": text}),
            thread(app.state.store.current()),
        )
        return public_state(await snapshot())
