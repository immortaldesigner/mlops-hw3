"""Каждая операция открывает короткую транзакцию. Вызов модели не удерживает соединение."""

import json
import re
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .config import DB, ROOT, SPACE, STATE, digest


def connect():
    if not DB or not re.fullmatch("[a-z][a-z0-9_]{0,48}", SPACE):
        raise ValueError("Проверьте DATABASE_URL и NIMBUS_SPACE")
    return psycopg.connect(
        DB,
        options=f"-c search_path={SPACE} -c statement_timeout=15000",
        connect_timeout=3,
        row_factory=dict_row,
    )


def initialize():
    from . import retrieval

    with connect() as db:
        db.execute(
            psycopg.sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(psycopg.sql.Identifier(SPACE))
        )
        db.execute((ROOT / "nimbus/schema.sql").read_text(encoding="utf8"))
        for a in STATE["accounts"]:
            db.execute(
                "INSERT INTO accounts VALUES (%s,%s) ON CONFLICT(tenant) DO UPDATE SET payload=EXCLUDED.payload",
                (a["tenant_id"], Jsonb(a)),
            )
        for s in STATE["service_statuses"]:
            db.execute(
                "INSERT INTO statuses VALUES (%s,%s,%s) ON CONFLICT(tenant_region,service) DO UPDATE SET payload=EXCLUDED.payload",
                (s["region"], s["service_id"], Jsonb(s)),
            )
        seed = retrieval.seed(db, ROOT / "data/knowledge.jsonl")
        # Импорт исключает выдачу номера между nextval и INSERT в domain.create.
        db.execute("LOCK TABLE tickets IN SHARE ROW EXCLUSIVE MODE")
        for t in STATE["tickets"]:
            db.execute(
                "INSERT INTO tickets(id,owner_id,tenant,payload) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                (t["ticket_id"], t["user_id"], t["tenant_id"], Jsonb(t)),
            )
        db.execute(
            """SELECT setval('ticket_number', max_id) FROM ticket_number,
               (SELECT max(substr(id,2)::bigint) max_id FROM tickets
                WHERE id ~ '^T[0-9]{1,18}$') imported
               WHERE max_id > last_value OR (max_id = last_value AND NOT is_called)"""
        )
        return seed


def begin(trace):
    user, dialog = trace["user"], trace["dialog"]
    fields = ("request_id", "trace_id", "state", "versions", "transitions", "ttft_ms")
    initial = {key: trace[key] for key in fields}
    with connect() as db:
        db.execute("INSERT INTO dialogs VALUES (%s,%s) ON CONFLICT DO NOTHING", (user, dialog))
        db.execute(
            "INSERT INTO requests(id,owner_id,dialog,state,trace) VALUES (%s,%s,%s,'running',%s)",
            (trace["request_id"], user, dialog, Jsonb(initial)),
        )


def finish(trace, question, answer, draft):
    with connect() as db:
        # После потери ответа на COMMIT повтор не создаёт вторую пару сообщений или проект.
        updated = db.execute(
            "UPDATE requests SET state=%s,trace=%s WHERE id=%s AND state='running'",
            (trace["state"], Jsonb(trace), trace["request_id"]),
        )
        if not updated.rowcount:
            return db.execute(
                "SELECT state FROM requests WHERE id=%s", (trace["request_id"],)
            ).fetchone()["state"]
        if trace["state"] != "completed":
            return trace["state"]
        if draft:
            uid, dialog = trace["user"], trace["dialog"]
            # Как и domain.create, сначала блокируем проекты. Второй запрос уже видит
            # тикет, если конкурирующая запись успела завершить COMMIT под блокировкой.
            db.execute(
                """SELECT id FROM proposals WHERE owner_id=%s AND dialog=%s
                   AND state IN ('draft','approved') FOR UPDATE""",
                (uid, dialog),
            )
            db.execute(
                """UPDATE proposals p SET state='expired' WHERE owner_id=%s AND dialog=%s
                   AND state IN ('draft','approved')
                   AND NOT EXISTS (SELECT FROM tickets WHERE proposal=p.id)""",
                (uid, dialog),
            )
            db.execute(
                "INSERT INTO proposals VALUES (%s,%s,%s,%s,%s,'draft',NULL)",
                (draft["id"], uid, dialog, Jsonb(draft["content"]), draft["fingerprint"]),
            )
        if question:
            for role, content in [("user", question), ("assistant", answer)]:
                db.execute(
                    "INSERT INTO messages VALUES (%s,%s,%s)", (trace["request_id"], role, content)
                )
        return trace["state"]


def fail_finish(trace):
    """Минимальная запись при отказе сохранения ответа, истории или проекта."""
    status = {
        "state": "storage_error",
        "transitions": ["running", "storage_error"],
        "errors": trace["errors"],
        "ttft_ms": trace["ttft_ms"],
        "duration_ms": trace["duration_ms"],
    }
    with connect() as db:
        db.execute(
            """UPDATE requests SET state='storage_error',trace=trace || %s
               WHERE id=%s AND state='running'""",
            (Jsonb(status), trace["request_id"]),
        )
        return db.execute(
            "SELECT state FROM requests WHERE id=%s", (trace["request_id"],)
        ).fetchone()["state"]


def history(user, dialog, pairs):
    with connect() as db:
        # Исключаем обе реплики только у обменов, использовавших устаревшие версии.
        rows = db.execute(
            """SELECT role,content FROM requests r JOIN messages m ON m.request_id=r.id
           WHERE r.owner_id=%s AND r.dialog=%s AND state='completed'
           AND NOT EXISTS (
               SELECT FROM jsonb_array_elements(r.trace->'memory') ref
               WHERE NOT EXISTS (
                   SELECT FROM facts f WHERE f.owner_id=r.owner_id AND f.key=ref->>'key'
                   AND f.version=(ref->>'version')::integer AND f.value IS NOT NULL))
           ORDER BY started DESC,role ASC LIMIT %s""",
            (user, dialog, 2 * pairs),
        ).fetchall()
        return [{"role": r["role"], "content": r["content"][:280]} for r in reversed(rows)]


def pending_service(user, dialog):
    with connect() as db:
        row = db.execute(
            """SELECT content->>'service_id' service FROM proposals p
               WHERE owner_id=%s AND dialog=%s AND state IN ('draft','approved')
               AND NOT EXISTS (SELECT FROM tickets WHERE proposal=p.id)
               ORDER BY state='draft' DESC LIMIT 1""",
            (user, dialog),
        ).fetchone()
        return row["service"] if row else None


def proposal(user, dialog, content):
    pid = uuid4().hex
    return {"id": pid, "content": content, "fingerprint": digest([user, dialog, pid, content])}


def approve(user, confirmation):
    with connect() as db:
        row = db.execute(
            """SELECT * FROM proposals WHERE id=%s AND owner_id=%s AND dialog=%s
            AND state IN ('draft','approved') FOR UPDATE""",
            (confirmation.proposal_id, user, confirmation.dialog),
        ).fetchone()
        if not row or row["fingerprint"] != digest(
            [user, row["dialog"], row["id"], row["content"]]
        ):
            raise ValueError("Предложение не найдено или устарело")
        db.execute(
            "UPDATE proposals SET state='approved',client_key=coalesce(client_key,%s) WHERE id=%s",
            (confirmation.idempotency_key, row["id"]),
        )
        return {"proposal_id": row["id"], "content": row["content"]}


if __name__ == "__main__":
    print(json.dumps(initialize(), ensure_ascii=False))
