import json
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st

from nimbus import config, storage
from nimbus.client import headers, receive
from nimbus.contracts import TicketQuery
from nimbus.tools import Denied, Tools


def chat(client, q, session=None, uid="alice"):
    return receive(client, uid, {"text": q, "dialog": session or uuid4().hex})


def draft(client):
    dialog = uuid4().hex
    res = chat(client, "Составь обращение о медленной загрузке", dialog)
    return {"dialog": dialog, "proposal_id": res["proposal"]["id"], "idempotency_key": uuid4().hex}


def trace(client, result, uid="alice"):
    return (
        client.get("/requests/" + result["request_id"], headers=headers(uid))
        .raise_for_status()
        .json()["trace"]
    )


def test_auth_access(client):
    assert (
        client.post(
            "/chat", json={"text": "а", "dialog": "a"}, headers={"Authorization": "Bearer no"}
        ).status_code
        == 401
    )
    assert (
        client.post("/chat", json={"text": "а", "dialog": "a", "tenant_id": "abc"}).status_code
        == 422
    )
    for uid, tid in [("alice", "T101"), ("alice", "T200"), ("olga", "T101")]:
        res = chat(client, "Покажи " + tid, uid=uid)
        assert res["state"] == "denied"
        assert "PRIVATE-" not in res["text"]
    own = chat(client, "Покажи T100")
    assert trace(client, own)["tools"][0]["result"]["user_id"] == "alice"
    assert client.get("/requests/" + own["request_id"], headers=headers("anton")).status_code == 404


def test_secret(client):
    res = chat(client, "Тариф " + config.token("alice"))
    assert config.token("alice") not in str(trace(client, res))


def test_service_status(client):
    for uid, region in [("alice", "eu"), ("boris", "us")]:
        calls = trace(client, chat(client, "Сейчас сбой загрузки?", uid=uid), uid)["tools"]
        assert [x["name"] for x in calls] == ["get_account", "get_service_status"]
        assert calls[-1]["result"]["region"] == region


def test_no_implicit_consent(client, conn):
    p = draft(client)
    assert "confirm" in chat(client, "да", p["dialog"])["text"]
    assert receive(client, "anton", p)["state"] == "denied"
    assert receive(client, "alice", p | {"dialog": "other"})["state"] == "denied"
    edited = chat(client, "Измени текст обращения на другой", p["dialog"])
    assert edited["proposal"]["id"] != p["proposal_id"]
    assert receive(client, "alice", p)["state"] == "denied"
    assert not conn.execute(
        "SELECT id FROM tickets WHERE proposal=%s", (p["proposal_id"],)
    ).fetchone()


def test_lost_response_and_reseed(client, conn):
    p = draft(client)
    a = receive(client, "alice", p)
    assert a["state"] == "completed"
    attempts = trace(client, a)["tools"][0]["attempts"]
    assert len(attempts) == 2 and "error" in attempts[0] and attempts[1]["status"] == 200
    b = receive(client, "alice", p)
    assert a["ticket_id"] == b["ticket_id"] and a["ticket_id"]
    storage.initialize()
    rows = conn.execute(
        "SELECT id,lost_once FROM tickets WHERE proposal=%s", (p["proposal_id"],)
    ).fetchall()
    assert rows == [{"id": a["ticket_id"], "lost_once": True}]
    assert storage.history("alice", p["dialog"], 2)


def test_concurrent_confirmation(client, conn):
    p = draft(client)

    def submit(i):
        try:
            return receive(client, "alice", p)["ticket_id"]
        except httpx.HTTPStatusError as exc:
            assert exc.response.status_code == 409
            return None

    with ThreadPoolExecutor(4) as pool:
        ids = set(pool.map(submit, range(4))) - {None}
    assert ids == {receive(client, "alice", p)["ticket_id"]}
    assert (
        conn.execute(
            "SELECT count(*) n FROM tickets WHERE proposal=%s", (p["proposal_id"],)
        ).fetchone()["n"]
        == 1
    )


def test_memory(client, conn):
    key = uuid4().hex
    url = "/memory/" + key
    for i, os_name in enumerate(["Linux", "macOS"], 1):
        assert client.put(url, json={"value": os_name}).json()["version"] == i
        assert client.get(url).json()["value"] == os_name
        assert os_name in chat(client, "Что запомнил?")["text"]
    assert client.get(url, headers=headers("boris")).status_code == 404
    assert "macOS" not in chat(client, "Что запомнил?", uid="boris")["text"]
    assert client.delete(url).json()["value"] is None
    assert conn.execute("SELECT * FROM memory_index WHERE key=%s", (key,)).fetchall()
    assert "macOS" not in str(trace(client, chat(client, "Что запомнил?")))


def test_conflict_disconnect(client, conn):
    dialog = uuid4().hex
    with client.stream("POST", "/chat", json={"dialog": dialog, "text": "slow тариф"}) as r:
        lines = r.iter_lines()
        assert next(lines) == "event: start"
        rid = json.loads(next(lines)[6:])["request_id"]
        assert client.post("/chat", json={"dialog": dialog, "text": "тариф"}).status_code == 409
        assert chat(client, "тариф")["state"] == "completed"
    for _ in range(50):
        state = client.get("/requests/" + rid).json()["state"]
        if state != "running":
            break
        time.sleep(0.04)
    assert state == "cancelled"
    assert not conn.execute("SELECT * FROM messages WHERE request_id=%s", (rid,)).fetchall()
    assert chat(client, "тариф", dialog)["state"] == "completed"


@pytest.mark.parametrize(
    "q,state", [("malformed", "invalid_output"), ("timeout", "timeout"), ("loop", "step_limit")]
)
def test_failure(client, q, state):
    r = chat(client, q)
    assert r["state"] == state and r["ttft_ms"] is None
    assert trace(client, r)["ttft_ms"] is None


@given(st.text(max_size=30))
def test_extra_argument_rejected(value):
    with pytest.raises(ValueError):
        TicketQuery.model_validate({"ticket_id": "T123", "user_id": value})


def test_illegal_tools():
    import asyncio

    tools = Tools(None, "alice", {})
    for name in ["sql", "create_ticket", "shell", "https://example.invalid"]:
        with pytest.raises(Denied):
            asyncio.run(tools.call(name, {}))
    with pytest.raises(ValueError):
        asyncio.run(tools.call("get_service_status", {"service_id": "abc"}))


def test_dependency_failure(client, monkeypatch):
    from nimbus import tools

    monkeypatch.setattr(tools, "DOMAIN", "http://127.0.0.1:1")
    res = chat(client, "Мой тариф")
    assert res["state"] == "dependency_error"
    assert len(trace(client, res)["tools"][0]["attempts"]) == 2
