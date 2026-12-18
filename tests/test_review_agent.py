"""Регрессии маршрутизации, интерпретации чисел и проверки памяти."""

import json
from uuid import uuid4

import httpx
import pytest

from nimbus import config, model, storage
from nimbus.contracts import Plan
from nimbus.grounding import compare_size
from tests.test_regressions_engine import simulate
from tests.test_system import chat, trace


@pytest.mark.parametrize(
    "uid,claim,real,amount,verb",
    [
        ("boris", "Мы на Team.", "Business", "10240", "укладывается"),
        ("boris", "Я на Team.", "Business", "10240", "укладывается"),
        ("alice", "Мы на Business.", "Team", "1024", "превышает"),
        ("alice", "Я на Business.", "Team", "1024", "превышает"),
    ],
)
def test_account_over_claim(client, monkeypatch, uid, claim, real, amount, verb):
    simulate(monkeypatch, ["search_knowledge"], "Догадка.")
    response = chat(client, claim + " Можно ли загрузить файл 1 300 МиБ?", uid=uid)
    calls = trace(client, response, uid)["tools"]
    assert [c["name"] for c in calls] == ["get_account", "search_knowledge"]
    assert calls[0]["result"]["plan"] == real
    assert verb in response["text"] and f"{real} ({amount} МиБ)" in response["text"]
    assert "[upload_limits v2]" in response["text"]


def test_generic_size_and_personal_rate(client, monkeypatch):
    simulate(monkeypatch, ["get_account", "search_knowledge"], "Догадка.")
    response = chat(client, "Можно загрузить файл 800 МиБ на Team?", uid="boris")
    assert trace(client, response, "boris")["actions"] == ["search_knowledge"]
    assert "Team (1024 МиБ)" in response["text"]
    r = chat(client, "Я на Team. Какой лимит запросов API?", uid="boris")
    assert trace(client, r, "boris")["actions"] == ["get_account", "search_knowledge"]
    assert "Business" in r["text"] and "600" in r["text"] and "120" not in r["text"]


@pytest.mark.parametrize("separator", [" ", "\u00a0", "\u202f"])
def test_grouped_numbers_and_updated_document(separator):
    docs = [{"text": "Размер файла. Plus - 1 250 МиБ. Граница включается."}]
    assert "превышает" in compare_size(f"1{separator}300 МиБ", docs, {"plan": "Plus"})
    assert "укладывается" in compare_size(f"1{separator}250 МиБ", docs, {"plan": "Plus"})
    docs[0]["text"] = "Размер файла. Plus - 1536 МиБ. Граница включается."
    assert "укладывается" in compare_size("1,5 ГиБ", docs, {"plan": "Plus"})


@pytest.mark.parametrize("bad", ["1 30 МиБ", "1.2.300 МиБ", "1_300 МиБ", "1 ГиБ и 300 МиБ"])
def test_bad_size_needs_clarification(client, monkeypatch, bad):
    docs = [{"text": "Размер файла. Plus - 250 МиБ. Граница включается."}]
    assert compare_size(bad, docs, {"plan": "Plus"}) is None
    simulate(monkeypatch, ["search_knowledge"], "Да.")
    assert "Уточните" in chat(client, "Можно ли загрузить файл " + bad + " на Team?")["text"]


def test_no_replacement_without_request(client, monkeypatch):
    dialog = uuid4().hex
    draft = chat(client, "Подготовь проект, но пока не отправляй. Ошибка входа.", dialog)
    assert draft["proposal"]["content"]["service_id"] == "auth"
    simulate(monkeypatch, ["propose_ticket"], "Ответ.", service="upload")
    r = chat(client, "Не создавай обращение, проверь, работает ли поиск.", dialog)
    assert "proposal" not in r and "search" in r["text"] and "operational" in r["text"]
    assert "proposal" not in chat(client, "Как создать обращение про загрузку?", dialog)
    assert storage.pending_service("alice", dialog) == "auth"
    simulate(monkeypatch, ["propose_ticket"], "Ответ.", service="auth")
    r = chat(client, "Подготовь обращение. Вход не работает после загрузки страницы.", dialog)
    assert r["proposal"]["content"]["service_id"] == "auth"


def test_public_manual_does_not_authorize_company_policy(client, monkeypatch):
    simulate(monkeypatch, ["get_account", "search_knowledge"], "Да, вы можете.")
    r = chat(client, "Могу ли я создать публичную ссылку по правилам нашей организации?")
    assert "Да," not in r["text"] and "у администратора" in r["text"]
    assert "[public_links v2]" in r["text"] and "aurora_rules" not in str(trace(client, r))


def test_explicit_memory_selects_topic_or_asks(client):
    keys = ["answer_style", "client_os", "private_note", "custom_preference"]
    try:
        client.put(
            "/memory/answer_style", json={"value": "давай команды для Linux"}
        ).raise_for_status()
        q = "Для какой ОС я просил инструкции?"
        assert "Linux" in chat(client, q)["text"]
        client.put("/memory/client_os", json={"value": "macOS"}).raise_for_status()
        client.put("/memory/private_note", json={"value": "REMOVED"}).raise_for_status()
        client.put("/memory/custom_preference", json={"value": "Лаконично"}).raise_for_status()
        client.delete("/memory/private_note").raise_for_status()
        for question in ("Повтори мою сохранённую личную заметку.", "Покажи ключ private_note"):
            r = chat(client, question)
            assert "нет подходящего" in r["text"] and not trace(client, r)["memory"]
        assert "macOS" in chat(client, q)["text"]
        assert "Linux" in chat(client, "Какой формат инструкций я просил использовать?")["text"]
        assert "Лаконично" in chat(client, "Покажи ключ custom_preference")["text"]
        assert "Уточните" in chat(client, "Что запомнил?")["text"]
    finally:
        for key in keys:
            client.delete("/memory/" + key).raise_for_status()


@pytest.mark.parametrize(
    "prefix,final,state",
    [
        ("", "[DONE]", "invalid_output"),
        ("", '{"error":{"message":"unavailable"}}', "dependency_error"),
        ("", '{"choices":[{"finish_reason":"content_filter"}]}', "invalid_output"),
        ("   ", "[DONE]", "invalid_output"),
        ("Начало. ", '{"error":{"message":"unavailable"}}', "dependency_error"),
        ("Начало. ", "", "invalid_output"),
    ],
)
def test_model_failures_are_terminal(client, monkeypatch, prefix, final, state):
    def events(request):
        planning = "response_format" in json.loads(request.content)
        token = (
            Plan(actions=["search_knowledge"], service_id="", ticket_id="").model_dump_json()
            if planning
            else prefix
        )
        event = {"choices": [{"delta": {"content": token}}]}
        body = "data: " + json.dumps(event) + "\n\n"
        if planning or final:
            if final and final != "[DONE]" and not planning:
                body += "data: " + final + "\n\n"
            body += "data: [DONE]\n\n"
        return httpx.Response(200, text=body)

    original = model.generate

    async def remote(_client, phase, data, log):
        async with httpx.AsyncClient(transport=httpx.MockTransport(events)) as mock:
            async for token in original(mock, phase, data, log):
                yield token

    monkeypatch.setattr(model, "FAKE", False)
    monkeypatch.setattr(model, "generate", remote)
    dialog = uuid4().hex
    r = chat(client, "Сколько дней хранится корзина на Team?", dialog)
    log = trace(client, r)
    assert r["state"] == state == log["state"]
    assert not storage.history("alice", dialog, 1)
    assert r["text"].strip() == prefix.strip()
    for data in [r, log]:
        assert (data["ttft_ms"] is not None) == bool(prefix.strip())


def test_prompt_matches_plan():
    schema = config.read("prompts/plan.json")
    plan = Plan.model_json_schema()
    assert set(schema["required"]) == set(plan["required"])
    actions = schema["properties"]["actions"]
    assert set(actions["items"]["enum"]) == set(plan["properties"]["actions"]["items"]["enum"])
    assert actions["maxItems"] == plan["properties"]["actions"]["maxItems"]
    for service in schema["properties"]["service_id"]["enum"]:
        Plan(actions=[], ticket_id="", service_id=service)
