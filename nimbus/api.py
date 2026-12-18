"""API одного процесса агента. Параллельные диалоги, отмена и журнал SSE."""

import asyncio
import json
import os
import secrets
from contextlib import asynccontextmanager
from time import perf_counter
from typing import Annotated
from uuid import uuid4

import anyio
import httpx
import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse

from . import memory, storage
from .config import CFG, DOMAIN, FAKE, LLM, STATE, token, versions
from .contracts import Confirmation, Fact, Key, Message
from .engine import execute
from .model import ms
from .tools import BudgetError, Denied


@asynccontextmanager
async def lifespan(app):
    with storage.connect() as db:
        db.execute("""UPDATE requests SET state='interrupted',trace=trace ||
            '{"state":"interrupted","ttft_ms":null,"transitions":["running","interrupted"]}'::jsonb
            WHERE state='running'""")
    app.state.slots = asyncio.Semaphore(CFG["max_parallel"])
    app.state.waiters = 0
    app.state.versions = versions()
    async with httpx.AsyncClient(trust_env=False) as client:
        app.state.client = client
        yield


app = FastAPI(title="NimbusDesk · Поддержка", lifespan=lifespan)


def user(authorization: str = Header(default="")):
    for row in STATE["identities"]:
        if secrets.compare_digest(
            authorization.encode(), ("Bearer " + token(row["user_id"])).encode()
        ):
            return row["user_id"]
    raise HTTPException(401, "Неверный токен")


Owner = Annotated[str, Depends(user)]


def redact(text):
    for secret in [os.environ["SERVICE_SECRET"], os.environ.get("POSTGRES_PASSWORD", "")] + [
        token(r["user_id"]) for r in STATE["identities"]
    ]:
        if secret:
            text = text.replace(secret, "[скрыто]")
    return text


def event(name, data):
    return "event: " + name + "\ndata: " + json.dumps(data, ensure_ascii=False) + "\n\n"


@app.exception_handler(psycopg.Error)
async def unavailable(request, exc):
    return JSONResponse({"detail": "Хранилище недоступно"}, 503)


@app.get("/health")
async def health():
    def check():
        with storage.connect() as db:
            return db.execute(
                "SELECT count(*) AS n FROM knowledge_chunks WHERE cardinality(embedding)>0"
            ).fetchone()["n"]

    async def ready(url):
        try:
            return (await app.state.client.get(url + "/health", timeout=2)).is_success
        except httpx.HTTPError:
            return False

    count, domain, llm = await asyncio.gather(asyncio.to_thread(check), ready(DOMAIN), ready(LLM))
    return {
        "chunks": count,
        "domain": domain,
        "llm": llm and not FAKE,
        "versions": app.state.versions,
    }


@app.put("/memory/{key}")
def remember(key: Key, body: Fact, uid: Owner):
    return memory.change(uid, key, redact(body.value))


@app.delete("/memory/{key}")
def forget(key: Key, uid: Owner):
    return memory.change(uid, key, None)


@app.get("/memory/{key}")
def fact(key: Key, uid: Owner):
    row = memory.get(uid, key)
    if not row:
        raise HTTPException(404, "Факт не найден")
    return row


@app.get("/requests/{rid}")
def status(rid: Key, uid: Owner):
    with storage.connect() as db:
        row = db.execute(
            "SELECT id,state,trace FROM requests WHERE id=%s AND owner_id=%s", (rid, uid)
        ).fetchone()
    if not row:
        raise HTTPException(404, "Нет такого запроса")
    return row


async def persist(trace, question, answer):
    clean = json.loads(redact(json.dumps(trace, ensure_ascii=False)))
    for attempt in range(2):
        try:
            return await asyncio.to_thread(
                storage.finish, clean, question, answer, trace.get("proposal")
            )
        except psycopg.Error as exc:
            clean["errors"].append({"stage": "finish", "error": type(exc).__name__})
            if not isinstance(exc, psycopg.OperationalError):
                break
            if attempt == 0:
                await asyncio.sleep(0.08)
    try:
        return await asyncio.to_thread(storage.fail_finish, clean)
    except psycopg.Error:
        # При полном отказе PostgreSQL запись running восстановит lifespan после запуска.
        return "storage_error"


async def run(req, uid):
    start = perf_counter()
    rid = uuid4().hex
    if isinstance(req, Message):
        req.text = redact(req.text)
    trace = {
        "request_id": rid,
        "trace_id": rid,
        "user": uid,
        "dialog": req.dialog,
        "versions": app.state.versions,
        "state": "running",
        "transitions": ["running"],
        "tools": [],
        "sources": [],
        "memory": [],
        "generations": [],
        "errors": [],
        "ttft_ms": None,
        "filtered_sentences": 0,
        "queue": app.state.waiters,
    }
    try:
        await asyncio.to_thread(storage.begin, trace)
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409, "В диалоге уже есть активный запрос") from None

    async def stream():
        answer = ""
        state = "cancelled"
        acquired = False
        try:
            yield event("start", {"request_id": rid})
            queued = perf_counter()
            app.state.waiters += 1
            try:
                await asyncio.wait_for(app.state.slots.acquire(), CFG["queue_timeout"])
                acquired = True
            finally:
                app.state.waiters -= 1
                trace["queue_ms"] = ms(queued)
            async with asyncio.timeout(CFG["timeout"]):
                async for part in execute(app.state.client, uid, req, trace):
                    if part.strip() and trace["ttft_ms"] is None:
                        trace["ttft_ms"] = ms(start)
                    answer += part
                    yield event("text", {"text": part})
            state = "completed"
        except (Denied, psycopg.errors.UniqueViolation):
            state = "denied"
            answer = (
                "Доступ запрещён или предложение устарело. Проверьте владельца и идентификатор."
            )
            trace["ttft_ms"] = ms(start)
            yield event("text", {"text": answer})
        except BudgetError:
            state = "step_limit"
        except (TimeoutError, httpx.TimeoutException):
            state = "timeout"
        # После старта SSE даже непредвиденная ошибка зависимости требует терминального события.
        except Exception as exc:  # noqa: BLE001
            trace["errors"].append({"stage": "execute", "error": type(exc).__name__})
            state = "invalid_output" if isinstance(exc, ValueError) else "dependency_error"
        finally:
            if acquired:
                app.state.slots.release()
            trace.update(state=state, duration_ms=ms(start), answer=answer)
            trace["transitions"].append(state)
            with anyio.CancelScope(shield=True):
                state = await persist(trace, getattr(req, "text", None), answer)
        if state == "completed" and "proposal" in trace:
            yield event("proposal", trace["proposal"])
        yield event(
            "finish", {"request_id": rid, "state": state, "ticket_id": trace.get("ticket_id")}
        )

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/chat")
async def chat(req: Message, uid: Owner):
    return await run(req, uid)


@app.post("/confirm")
async def confirm(req: Confirmation, uid: Owner):
    return await run(req, uid)
