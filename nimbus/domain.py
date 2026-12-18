"""Отдельный HTTP-сервис. Права и повтор записи проверяются и здесь."""

import os
import secrets
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from psycopg.types.json import Jsonb

from .config import STATE, digest
from .contracts import Account, Create, ServiceQuery, Status, Strict, Ticket, TicketQuery
from .storage import connect

app = FastAPI(title="NimbusDesk")


def principal(x_service: str = Header(), x_actor: str = Header()):
    if secrets.compare_digest(x_service.encode(), os.environ["SERVICE_SECRET"].encode()):
        for who in STATE["identities"]:
            if who["user_id"] == x_actor:
                return who
    raise HTTPException(403, "Нет доступа")


Who = Annotated[dict, Depends(principal)]


@app.get("/health")
def health():
    with connect() as db:
        db.execute("SELECT id FROM tickets LIMIT 1")
    return {"ok": True}


@app.post("/get_account", response_model=Account)
def account(args: Strict, who: Who):
    with connect() as db:
        return db.execute(
            "SELECT payload FROM accounts WHERE tenant=%s", (who["tenant_id"],)
        ).fetchone()["payload"]


@app.post("/get_service_status", response_model=Status)
def service(args: ServiceQuery, who: Who):
    with connect() as db:
        row = db.execute(
            """SELECT s.payload FROM statuses s JOIN accounts a ON s.tenant_region=a.payload->>'region'
            WHERE a.tenant=%s AND s.service=%s""",
            (who["tenant_id"], args.service_id),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Неизвестный сервис")
        return row["payload"]


@app.post("/get_ticket", response_model=Ticket)
def ticket(args: TicketQuery, who: Who):
    with connect() as db:
        row = db.execute(
            "SELECT payload FROM tickets WHERE id=%s AND owner_id=%s AND tenant=%s",
            (args.ticket_id, who["user_id"], who["tenant_id"]),
        ).fetchone()
        if not row:
            raise HTTPException(403, "Нет доступа к обращению")
        return row["payload"]


@app.post("/create_ticket", response_model=Ticket)
def create(args: Create, who: Who):
    pid = args.proposal_id
    body = args.content.model_dump()
    uid, tenant = who["user_id"], who["tenant_id"]
    lose = os.getenv("NIMBUS_FAULT") == "lost_write_response_once"
    with connect() as db:
        # FOR UPDATE сериализует параллельные повторы одного предложения.
        p = db.execute(
            "SELECT * FROM proposals WHERE id=%s AND owner_id=%s AND state='approved' FOR UPDATE",
            (pid, uid),
        ).fetchone()
        if not p or p["fingerprint"] != digest([uid, p["dialog"], pid, body]):
            raise HTTPException(403, "Требуется подтверждение")
        old = db.execute(
            "SELECT payload FROM tickets WHERE proposal=%s AND owner_id=%s AND tenant=%s",
            (pid, uid, tenant),
        ).fetchone()
        if old:
            return old["payload"]
        # Совместима с другими вставками, но не с повторным импортом номеров.
        db.execute("LOCK TABLE tickets IN ROW EXCLUSIVE MODE")
        num = db.execute("SELECT nextval('ticket_number') AS n").fetchone()["n"]
        t = Ticket(**body, user_id=uid, tenant_id=tenant, ticket_id=f"T{num}", status="open")
        db.execute(
            "INSERT INTO tickets VALUES (%s,%s,%s,%s,%s,%s)",
            (t.ticket_id, uid, tenant, Jsonb(t.model_dump()), pid, lose),
        )
    if lose:
        # Неверная длина заставляет HTTP-сервер закрыть сокет без тела после COMMIT.
        return StreamingResponse(iter(()), headers={"Content-Length": "1"})
    return t
