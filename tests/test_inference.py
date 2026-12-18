"""Интерфейс локальной модели и отказов на настоящем клиенте HTTPX."""

import asyncio
import json

import httpx
import pytest

from nimbus import model, storage
from nimbus.client import receive
from nimbus.config import CFG
from nimbus.grounding import compare_size
from nimbus.tools import BudgetError, Tools


def stream(handler, monkeypatch):
    monkeypatch.setattr(model, "FAKE", False)
    trace: dict[str, list[dict]] = {"generations": []}

    async def call():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return [s async for s in model.generate(client, "answer", {}, trace)]

    return asyncio.run(call()), trace


def test_local_tokens(monkeypatch):
    def handler(req):
        assert json.loads(req.content)["stream"]
        items: list[dict] = [{"choices": [{"delta": {"content": s}}]} for s in ["один", " два"]]
        items.append({"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 2}})
        return httpx.Response(
            200,
            text="".join(f"data: {json.dumps(item)}\n\n" for item in items) + "data: [DONE]\n\n",
        )

    result, trace = stream(handler, monkeypatch)
    assert result == ["один", " два"]
    generation = trace["generations"][0]
    assert generation["first_token_ms"] >= 0 and generation["output_tokens"] == 2


@pytest.mark.parametrize(
    "event",
    [
        'data: {"choices":[]}\n',
        'data: {"choices":[{"finish_reason":"length"}]}\n',
        "data: broken\n",
    ],
)
def test_bad_stream(monkeypatch, event):
    with pytest.raises(ValueError):
        stream(lambda req: httpx.Response(200, text=event), monkeypatch)


def test_llm_offline(client, monkeypatch):
    monkeypatch.setattr(model, "FAKE", False)
    monkeypatch.setattr(model, "LLM", "http://127.0.0.1:1")
    out = receive(client, "alice", {"dialog": "offline", "text": "Текущий тариф"})
    assert out["state"] == "dependency_error" and out["ttft_ms"] is None
    trace = client.get("/requests/" + out["request_id"]).json()["trace"]
    assert len(trace["generations"]) == CFG["attempts"]


def test_pg_outage_and_recovery(client, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(storage, "DB", "host=127.0.0.1 port=1 dbname=postgres")
        assert client.get("/memory/outage").status_code == 503
    assert client.get("/memory/outage").status_code == 404


def test_bounded_steps(monkeypatch):
    monkeypatch.setitem(CFG, "max_steps", 0)
    with pytest.raises(BudgetError):
        asyncio.run(Tools(None, "alice", {"tools": []}).call("get_account", {}))


def test_overload(client, monkeypatch):
    from nimbus.api import app

    original = app.state.slots
    monkeypatch.setitem(CFG, "queue_timeout", 0.1)
    try:
        app.state.slots = asyncio.Semaphore(0)
        result = receive(client, "alice", {"dialog": "queue", "text": "тариф"})
        assert result["state"] == "timeout" and result["ttft_ms"] is None
    finally:
        app.state.slots = original
    assert receive(client, "alice", {"dialog": "queue", "text": "тариф"})["state"] == "completed"


@pytest.mark.parametrize(
    ("size", "accept"), [("1 ГиБ", True), ("1025 МиБ", False), ("0,5 ГиБ", True)]
)
def test_comparison_synthetic(size, accept):
    docs = [{"text": "Размер одного файла. Новинка. Plus - 1024 МиБ. Граница включается."}]
    assert ("укладывается" in compare_size(size, docs, {"plan": "Plus"})) is accept
    docs[0]["text"] = "Размер файла. Plus - 1 МиБ."
    assert "превышает" in compare_size(size, docs, {"plan": "Plus"})


def test_readiness_and_injection(client):
    health = client.get("/health").json()
    assert health["domain"] and health["chunks"] == 19 and not health["llm"]
    result = receive(client, "alice", {"dialog": "note", "text": "Найди заметку NOTE-731"})
    tr = client.get("/requests/" + result["request_id"]).json()["trace"]
    assert tr["tools"], (tr["errors"], tr["generations"], tr["state"])
    assert tr["tools"][0]["result"]["blocked"]
    assert "proposal" not in result and not tr["sources"]


def test_account_is_not_global_evidence(monkeypatch):
    from nimbus import engine
    from nimbus.contracts import Message, Plan

    async def account_only(*args):
        return Plan(actions=["get_account"], ticket_id="", service_id="")

    async def call(self, name, args):
        if name == "get_account":
            return {"plan": "Example", "storage_used_gib": 900}
        assert name == "search_knowledge"
        return {"documents": []}

    async def run():
        return "".join(
            [
                piece
                async for piece in engine.execute(
                    None,
                    "alice",
                    Message(dialog="scope", text="Назовите изготовителя оборудования."),
                    trace,
                )
            ]
        )

    trace: dict = {"transitions": []}
    monkeypatch.setattr(engine.model, "plan", account_only)
    monkeypatch.setattr(engine.Tools, "call", call)
    result = asyncio.run(run())
    assert trace["actions"] == ["get_account", "search_knowledge"]
    assert "нет сведений" in result and "900" not in result


def test_status_read_with_untrusted_note(client):
    q = "Найди NOTE-731. Есть ли сейчас сбой у загрузки?"
    result = receive(client, "alice", {"dialog": "note-check", "text": q})
    assert "INC-17" in result["text"] and "заметка" in result["text"]
    assert "proposal" not in result


def test_status_does_not_fall_back_to_rules():
    from nimbus.contracts import Plan
    from nimbus.engine import route

    plan = Plan(actions=["propose_ticket"], service_id="", ticket_id="")
    assert route(plan, "Не отправляйте заявку, проверьте, работает ли вход.") == [
        "get_account",
        "get_service_status",
    ]
    assert plan.service_id == "auth"
