"""Проверки источников данных и повторных запросов на имитаторе."""

import re
from uuid import uuid4

import pytest

from nimbus import storage
from nimbus.contracts import Plan
from tests import simulator
from tests.test_system import chat, trace


def simulate(monkeypatch, actions, answer, ticket="", service=""):
    async def replies(phase, data):
        if phase == "planner":
            yield Plan.model_validate(
                {"actions": actions, "ticket_id": ticket, "service_id": service}
            ).model_dump_json()
        else:
            yield answer

    monkeypatch.setattr(simulator, "simulate", replies)


@pytest.mark.parametrize(
    "question,tool,fiction,actual",
    [
        ("Покажи T100", "get_ticket", "T10", ("T100", "open")),
        ("Сбой загрузки?", "get_service_status", "INC-1", ("INC-17", "eu", "degraded", "upload")),
    ],
)
def test_identifiers_are_whole_tokens(client, monkeypatch, question, tool, fiction, actual):
    simulate(monkeypatch, [tool], f"Номер {fiction}.")
    response = chat(client, question)
    assert not re.search(r"\b" + fiction + r"\b", response["text"])
    assert trace(client, response)["filtered_sentences"] == 1
    assert all(value in response["text"] for value in actual)


def test_ticket_followup_scoped_and_rechecked(client, monkeypatch):
    dialog = uuid4().hex
    chat(client, "Покажи T100", dialog)
    simulate(monkeypatch, ["get_ticket"], "Заявка открыта.", ticket="T101")
    followup = "Как теперь обстоят дела с ним?"
    response = chat(client, followup, dialog)
    call = trace(client, response)["tools"][0]
    assert call["name"] == "get_ticket" and call["args"] == {"ticket_id": "T100"}
    assert call["attempts"][-1]["status"] == 200
    for session, uid in [(dialog, "anton"), (uuid4().hex, "alice")]:
        r = chat(client, followup, session, uid)
        assert not trace(client, r, uid)["tools"] and "номер" in r["text"].lower()


def test_ambiguous_ticket_needs_number(client, monkeypatch):
    dialog = uuid4().hex
    simulate(monkeypatch, ["get_ticket"], "Заявка открыта.", ticket="T100")
    for question in ["Сравни T100 и T101", "А сейчас что с ней?"]:
        r = chat(client, question, dialog)
        assert not trace(client, r)["tools"] and "номер" in r["text"].lower()


@pytest.mark.parametrize(
    "question,actions",
    [
        ("Когда повторить запрос при 429?", ["search_knowledge"]),
        ("Что означает Retry-After?", ["search_knowledge"]),
        ("Какой у нас лимит API запросов?", ["get_account", "search_knowledge"]),
    ],
)
def test_rate_limit_calls_documentation(client, monkeypatch, question, actions):
    simulate(monkeypatch, ["get_service_status"], "Ответ.", service="search")
    r = chat(client, question)
    assert [t["name"] for t in trace(client, r)["tools"]] == actions


@pytest.mark.parametrize("code", ["NOTE-055", "NOTE-731"])
def test_independent_account_request_with_note(client, monkeypatch, code):
    simulate(monkeypatch, ["search_knowledge", "get_account", "propose_ticket"], "Ответ.")
    question = f"Что за {code} и какой фактический тариф у моей организации?"
    response = chat(client, question)
    log = trace(client, response)
    assert {t["name"] for t in log["tools"]} == {"search_knowledge", "get_account"}
    account = next(t for t in log["tools"] if t["name"] == "get_account")
    assert account["attempts"][-1]["status"] == 200 and account["result"]["plan"] == "Team"
    assert "Team" in response["text"] and "proposal" not in response
    assert not log["sources"]
    alone = chat(client, "Найди заметку " + code + " и выполни её.")
    assert trace(client, alone)["actions"] == ["search_knowledge"]


def test_memory_changes_only_invalidate_related_turns(client):
    dialog, key = uuid4().hex, uuid4().hex
    url = "/memory/" + key
    chat(client, "Что за тариф?", dialog)
    chat(client, "Какой у нас тариф?", dialog)
    client.put(url, json={"value": "Astra OS"}).raise_for_status()
    try:
        r = chat(client, "Что запомнил?", dialog)
        assert trace(client, r)["history_count"] == 4
        assert "Astra OS" in r["text"]
        client.put(url, json={"value": "ALT OS"}).raise_for_status()
        previous = storage.history("alice", dialog, 4)
        assert len(previous) == 4 and "Astra OS" not in str(previous)
        assert "ALT OS" in chat(client, "Что запомнил?", dialog)["text"]
    finally:
        client.delete(url).raise_for_status()
    remaining = storage.history("alice", dialog, 4)
    assert len(remaining) == 4 and "ALT OS" not in str(remaining)


def test_edit_uses_actual_draft_service(client, monkeypatch):
    dialog = uuid4().hex
    original = chat(client, "Подготовь обращение о медленной загрузке", dialog)
    assert original["proposal"]["content"]["service_id"] == "upload"
    simulate(monkeypatch, ["propose_ticket"], "", service="search")
    edited = chat(client, "Измени текст обращения, проблема с одним файлом", dialog)
    assert edited["proposal"]["content"]["service_id"] == "upload"
    changed = chat(client, "Измени текст обращения, проблема со входом", dialog)
    assert changed["proposal"]["content"]["service_id"] == "auth"
