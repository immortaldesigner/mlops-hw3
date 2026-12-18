"""Контракты записи при сбоях и повторной загрузке данных."""

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg
import pytest
from fastapi import FastAPI

from nimbus import api, storage, tools
from nimbus.client import receive
from tests.test_system import chat, draft, trace


def test_replace_after_failed_confirmation(client, conn, monkeypatch):
    p = draft(client)
    with monkeypatch.context() as patch:
        patch.setattr(tools, "DOMAIN", "http://127.0.0.1:1")
        assert receive(client, "alice", p)["state"] == "dependency_error"
    edited = chat(client, "Измени текст обращения, проблема с поиском", p["dialog"])
    assert edited["proposal"]["id"] != p["proposal_id"]
    assert receive(client, "alice", p)["state"] == "denied"
    assert not conn.execute(
        "SELECT id FROM tickets WHERE proposal=%s", (p["proposal_id"],)
    ).fetchall()


def test_created_ticket_still_replayable_after_another_draft(client):
    p = draft(client)
    rid = receive(client, "alice", p)["ticket_id"]
    assert rid
    assert chat(client, "Составь обращение о сбое входа", p["dialog"])["proposal"]
    assert receive(client, "alice", p)["ticket_id"] == rid


@pytest.mark.parametrize("route", ["chat", "memory"])
def test_no_nul(client, conn, route):
    name = uuid4().hex
    bad = "Текст \x00 обрывается"
    if route == "memory":
        response = client.put("/memory/" + name, json={"value": bad})
        assert response.status_code == 422
        assert client.get("/memory/" + name).status_code == 404
    else:
        response = client.post("/chat", json={"dialog": name, "text": bad})
        assert response.status_code == 422
        assert not conn.execute("SELECT id FROM requests WHERE dialog=%s", (name,)).fetchall()
        assert chat(client, "Мой тариф?", name)["state"] == "completed"


@pytest.mark.parametrize("after_commit", [False, True])
def test_retry_finish_once(client, monkeypatch, after_commit):
    finish = storage.finish
    dialog = uuid4().hex
    calls = 0

    def transient(*args):
        nonlocal calls
        calls += 1
        if calls == 1:
            if after_commit:
                finish(*args)
            raise psycopg.OperationalError("temporary write outage")
        return finish(*args)

    with monkeypatch.context() as patch:
        patch.setattr(storage, "finish", transient)
        result = chat(client, "Составь обращение о загрузке", dialog)
    assert result["state"] == trace(client, result)["state"] == "completed"
    assert calls == 2
    assert len(storage.history("alice", dialog, 2)) == 2
    assert chat(client, "Мой тариф?", dialog)["state"] == "completed"


def test_finish_failure_fallback(client, monkeypatch):
    dialog = uuid4().hex

    def fail(*args):
        raise psycopg.OperationalError("failed recording full trace")

    with monkeypatch.context() as patch:
        patch.setattr(storage, "finish", fail)
        result = chat(client, "Мой тариф?", dialog)
    saved = trace(client, result)
    assert saved["state"] == result["state"] == "storage_error"
    assert saved["request_id"] == result["request_id"] and saved["versions"]
    assert not storage.history("alice", dialog, 2)
    assert chat(client, "Мой тариф?", dialog)["state"] == "completed"


def test_reseed_skips_reserved_numbers(client, conn, monkeypatch):
    start = conn.execute("SELECT nextval('ticket_number') n").fetchone()["n"]
    seeds = storage.STATE["tickets"]
    extra = [seeds[0] | {"ticket_id": f"T{start + offset}"} for offset in (1, 2)]
    with monkeypatch.context() as patch:
        patch.setitem(storage.STATE, "tickets", [*seeds, *extra])
        storage.initialize()
    storage.initialize()
    request = draft(client)
    result = receive(client, "alice", request)
    assert result["state"] == "completed"
    assert int(result["ticket_id"][1:]) > start + 2
    assert conn.execute(
        "SELECT id FROM tickets WHERE proposal=%s", (request["proposal_id"],)
    ).fetchall() == [{"id": result["ticket_id"]}]


def test_import_excludes_number_allocation(client, conn):
    p = draft(client)
    conn.execute("LOCK TABLE tickets IN SHARE ROW EXCLUSIVE MODE")
    current = conn.execute("SELECT last_value, is_called FROM ticket_number").fetchone()
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(receive, client, "alice", p)
        try:
            end = time.monotonic() + 2
            while not conn.execute(
                """SELECT 1 FROM pg_locks WHERE relation='tickets'::regclass
                   AND NOT granted AND mode='RowExclusiveLock'"""
            ).fetchone():
                assert time.monotonic() < end, "Создание не дождалось блокировки импорта"
                time.sleep(0.02)
            assert (
                current
                == conn.execute("SELECT last_value, is_called FROM ticket_number").fetchone()
            )
        finally:
            conn.rollback()
        assert pending.result()["state"] == "completed"


def test_restart_trace(client, monkeypatch):
    # Имитируем остановку после begin, до сохранения результата.
    async def restart():
        async with api.lifespan(FastAPI()):
            pass

    with monkeypatch.context() as patch:
        patch.setattr(storage, "finish", lambda *args: None)
        result = chat(client, "Тариф", uuid4().hex)
    assert trace(client, result).get("state", "running") == "running"
    asyncio.run(restart())
    recovered = trace(client, result)
    assert recovered["state"] == "interrupted" and recovered["ttft_ms"] is None
    assert recovered["request_id"] == result["request_id"]
    assert recovered["versions"] == api.app.state.versions
