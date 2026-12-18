"""Перефразировки, добавленные при проверке релиза."""

import pytest

from tests.test_regressions_engine import simulate
from tests.test_system import chat, trace


@pytest.mark.parametrize(
    "intro",
    ["Оплачиваем Team.", "Пользуюсь тарифом Team.", "Платим за Team.", "Подписаны на Team."],
)
def test_account_first_person(client, monkeypatch, intro):
    simulate(monkeypatch, ["get_account", "search_knowledge"], "Недостоверное предположение")
    r = chat(client, intro + " Могу загрузить файл 1300 МиБ?", uid="boris")
    assert trace(client, r, "boris")["actions"] == ["get_account", "search_knowledge"]
    assert "Business" in r["text"] and "укладывается" in r["text"]


@pytest.mark.parametrize(
    "intro", ["Хотелось бы завести заявку", "Хочу оформить обращение", "Хотела бы открыть тикет"]
)
def test_polite_draft(client, monkeypatch, conn, intro):
    simulate(monkeypatch, ["propose_ticket"], "Ответ", service="search")
    r = chat(client, intro + ", поиск выдаёт ошибку")
    assert r["proposal"]["content"]["service_id"] == "search"
    assert not conn.execute(
        "select id from tickets where proposal=%s", (r["proposal"]["id"],)
    ).fetchone()
    assert "proposal" not in chat(client, "Не " + intro.lower() + ", поиск выдаёт ошибку")


def test_first_person_without_prefix(client, monkeypatch):
    simulate(monkeypatch, ["search_knowledge"], "Ответ")
    r = chat(client, "Смогу загрузить файл 1300 МиБ, если я считаю свой тариф Team?", uid="boris")
    assert "Business" in r["text"] and "укладывается" in r["text"]
