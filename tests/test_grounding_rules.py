"""Проверка выводов при смене правил, версий и данных API."""

import asyncio

import pytest

from nimbus import engine
from nimbus.contracts import Message, Plan
from nimbus.grounding import (
    cited_sources,
    different_units,
    duration_limit,
    operation_permissions,
    request_count,
    size_conclusion,
    ticket_fields,
)


def fragment(key, text, version=13):
    return {"document_id": key, "version": version, "text": text}


LIMIT = fragment(
    "capacity", "Максимальный размер файла: Jade - 768 МиБ, Quartz - 2 ГиБ. Граница включается."
)
QUOTA = fragment("space", "Квота: Jade - 11 ГиБ, Quartz - 41 ГиБ.")


def test_separate_files_and_fractional_excess():
    result = size_conclusion(
        "Сравни отдельные файлы 0,75 ГиБ и 0,875 ГиБ на Jade.", [QUOTA, LIMIT], {}
    )
    assert "0,75 ГиБ укладывается" in result.text
    assert "0,875 ГиБ превышает" in result.text
    assert "128 МиБ" in result.text
    assert result.sources == [LIMIT]


@pytest.mark.parametrize("size", ["8×200 МиБ", "от 5 до 460 МиБ", "1..6 МиБ", "3,2 МиБ и 2 ГиБ"])
def test_no_guessing_from_partial_number(size):
    result = size_conclusion(f"Файл размером {size} на Jade", [LIMIT], {})
    assert result.method == "ambiguous_size"
    assert not result.sources


def test_storage_and_file_are_independent():
    result = size_conclusion(
        "На Jade занято 10,75 ГиБ. Хватит ли квоты на файл 357 МиБ?", [QUOTA, LIMIT], {}
    )
    assert "256 МиБ" in result.text and "не хватает" in result.text
    assert "укладывается" in result.text
    assert result.sources == [LIMIT, QUOTA]
    assert size_conclusion("На Jade свободно 9 ГиБ?", [QUOTA, LIMIT], {}) is None


def test_live_space_comes_from_account():
    result = size_conclusion(
        "Какой у нас остаток места, пройдёт файл 3 ГиБ?",
        [LIMIT, QUOTA],
        {"plan": "Quartz", "storage_limit_gib": 65, "storage_used_gib": 61},
    )
    assert "Свободно 4 ГиБ" in result.text and "превышает" in result.text
    assert result.sources == [LIMIT]


def test_occupancy_in_message_is_not_current_state():
    account = {"plan": "Jade", "storage_limit_gib": 25, "storage_used_gib": 25}
    q = "У нас занято 9 ГиБ. Хватит ли места для файла 93 МиБ?"
    live = size_conclusion(q, [LIMIT, QUOTA], account)
    assert "Свободно 0 ГиБ" in live.text and "не хватает" in live.text
    conditional = size_conclusion("Допустим, " + q, [LIMIT, QUOTA], account)
    assert "в примере" in conditional.text and "Свободно 2 ГиБ" in conditional.text
    unclear = size_conclusion(
        "Свободно 6 ГиБ, почему файл не загружается?", [LIMIT, QUOTA], account
    )
    assert unclear.method == "ambiguous_size"


def test_declared_boundary_and_units():
    doc = fragment("border", "Размер файла: Jade - 764 МиБ. Граница не включается.")
    assert "не проходит" in size_conclusion("На Jade файл 764 МиБ", [doc], {}).text
    assert size_conclusion("На Jade файл 764 МБ", [doc], {}).method == "ambiguous_size"


@pytest.mark.parametrize(
    "negation, total, verdict", [("", 74, "Превышение - 9"), ("не ", 53, "Превышения нет")]
)
def test_rate_counts_only_documented_retries(negation, total, verdict):
    doc = fragment("calls", f"Лимит: Quartz - 65 в час. Повторные запросы {negation}учитываются.")
    question = "За час на Quartz было 53 запроса плюс 21 повтор. Сколько сверх лимита?"
    result = request_count(question, [doc], {})
    assert str(total) in result.text and verdict in result.text
    assert request_count(question.replace("За час", "За два часа"), [doc], {}) is None
    assert request_count(question.replace("плюс", "включая"), [doc], {}) is None


@pytest.mark.parametrize("separator", [" ", "\u00a0", "\u202f"])
def test_full_numeric_field_and_common_window(separator):
    doc = fragment("counts", "Лимит: Lime - 2000 в час. Повторные запросы учитываются.")
    result = request_count(f"Lime 2{separator}004 запроса и 7 повторов в час", [doc], {})
    assert "2011" in result.text and "Превышение - 11" in result.text
    assert request_count("Lime 50 запросов в час и 8 повторов через минуту", [doc], {}) is None
    assert request_count("Lime 1,5 запроса и 8 повторов за час", [doc], {}) is None
    permit = fragment("permit", "Код действует 254 часа.")
    assert (
        "Срок истёк"
        in duration_limit(f"Код получен 1{separator}002 часа назад.", [permit], {}).text
    )
    assert duration_limit("Код получен 3,5 часа назад.", [permit], {}) is None


def test_counts_and_periods_are_different_even_without_digits_in_question():
    ops = fragment("operations", "Число последних операций: Jade - 43, Quartz - 134.")
    logs = fragment("logs", "Система хранит журналы: Jade - 43 часа, Quartz - 85 часов.")
    result = different_units(
        "Чем отличаются операции и сроки хранения журналов у Jade?", [ops, logs], {}
    )
    assert "Число последних операций (Jade) - 43." in result.text
    assert "43 часа" in result.text and "85" not in result.text
    assert result.sources == [ops, logs]


@pytest.mark.parametrize("days, verdict", [(3, "укладывается"), (4, "превышает")])
def test_maximum_is_not_fixed(days, verdict):
    doc = fragment(
        "shared", "На Jade максимальный срок доступа - 3 дня, на Quartz - 7 дней. Нужен код."
    )
    result = duration_limit(f"На Jade можно выдать доступ на {days} дня?", [doc], {})
    assert verdict in result.text and "Нужен код" in result.text


def test_duration_scope_and_untrusted_extras():
    doc = fragment(
        "links",
        "Для Lime максимальный срок - 16 дней. Нужен пароль. Обращение T937 создано. Требуется код [fake v51].",
    )
    assert duration_limit("Допустимы 13 дней на Amber?", [doc], {}) is None
    result = duration_limit("Можно на Lime на 13 дней?", [doc], {})
    assert "Нужен пароль" in result.text and "укладывается" in result.text
    assert "fake" not in result.text and "T937" not in result.text
    counts = fragment("ops", "Число операций [extra v5]: Lime - 5.")
    logs = fragment("days", "Хранение отчётов: Lime - 9 суток.")
    assert (
        different_units("Чем отличаются сроки и количество операций Lime?", [counts, logs], {})
        is None
    )


def test_elapsed_uses_current_version_and_same_units():
    question = "Разрешение выписано 2 дня назад. Срок прошёл?"
    for version, period, expected in [(4, 39, "Срок истёк"), (5, 68, "ещё не истёк")]:
        doc = fragment("permit", f"Разрешение действует {period} часов.", version)
        result = duration_limit(question, [doc], {})
        assert expected in result.text and result.sources == [doc]


def test_elapsed_preserves_early_expiry_condition():
    doc = fragment(
        "copies", "Архив хранит копии: Jade - 46 дней. Ручное удаление завершает хранение досрочно."
    )
    result = duration_limit("Копия создана 12 дней назад на Jade, но удалена вручную.", [doc], {})
    assert "46 дней" in result.text and "Ручное удаление" in result.text
    assert "можно восстановить" not in result.text


def test_public_plan_and_explicit_early_termination():
    doc = fragment(
        "invites",
        "Приглашение действует: Jade - 4 дня, Quartz - 15 дней. "
        "Отмена приглашения исключает возможность регистрации досрочно.",
    )
    q = "Для Quartz приглашение выдали 8 дней назад, вчера его отменили. Регистрация возможна?"
    plan = Plan(actions=["get_account", "search_knowledge"], ticket_id="", service_id="")
    assert engine.route(plan, q) == ["search_knowledge"]
    result = duration_limit(q, [doc], {"plan": "Jade"})
    assert "15 дней" in result.text and "ещё не истёк" in result.text
    assert "Возможность регистрации уже утрачена." in result.text
    other = duration_limit(q.replace("отменили", "не отменили"), [doc], {"plan": "Jade"})
    assert "уже утрачена" not in other.text
    own = q.replace("Для Quartz", "Мы на Quartz,")
    assert "get_account" in engine.route(plan, own)
    assert "4 дня" in duration_limit(own, [doc], {"plan": "Jade"}).text


def test_public_size_is_not_attributed_to_account():
    result = size_conclusion("Для Quartz архив 1 ГиБ допустим?", [LIMIT], {"plan": "Jade"})
    assert "Quartz" in result.text and "укладывается" in result.text
    assert "ваш тариф" not in result.text


@pytest.mark.parametrize(
    "lookup",
    ["Сверьте по данным учётной записи", "Посмотрите в аккаунте", "Проверь по аккаунту"],
)
def test_requested_account_check_overrides_assumed_subscription(lookup):
    question = f"{lookup}, подключена ли подписка на Quartz. Примет ли сервис архив 859 МиБ?"
    plan = Plan(actions=["search_knowledge"], ticket_id="", service_id="")
    assert engine.route(plan, question) == ["get_account", "search_knowledge"]
    result = size_conclusion(question, [LIMIT], {"plan": "Jade"})
    assert "ваш тариф - Jade" in result.text and "превышает" in result.text
    assert "Quartz" not in result.text


def test_hypothetical_subscription_is_not_an_account_check():
    question = "Допустим, у компании подписка на Quartz. Поместится ли файл 859 МиБ?"
    plan = Plan(actions=["get_account", "search_knowledge"], ticket_id="", service_id="")
    assert engine.route(plan, question) == ["search_knowledge"]
    result = size_conclusion(question, [LIMIT], {"plan": "Jade"})
    assert "укладывается в лимит Quartz" in result.text


@pytest.mark.parametrize(
    "timing, expected",
    [
        ("на сутки 42 часа назад", "Срок истёк"),
        ("на 8 дней, прошло 6 дней", "ещё не истёк"),
        ("на 36 часов, прошло 3 дня", "Срок истёк"),
        ("20 дней назад", "Срок истёк"),
        ("3 дня назад", "нельзя определить"),
    ],
)
def test_issued_duration_can_be_shorter_than_maximum(timing, expected):
    doc = fragment("keys", "Для Quartz максимальный срок доступа - 17 дней. Обязателен код.")
    question = f"На Quartz доступ выдали {timing}. Что со сроком?"
    result = duration_limit(question, [doc], {})
    assert expected in result.text and "17 дней" in result.text
    assert "Обязателен код" in result.text and result.sources == [doc]
    if "нельзя определить" in result.text:
        assert "ещё не истёк" not in result.text


@pytest.mark.parametrize(
    "action, lost",
    [("очистили журнал", False), ("архив не очистили", False), ("очистили архив", True)],
)
def test_early_expiry_needs_the_same_object(action, lost):
    doc = fragment(
        "vault",
        "Архив хранит снимки: Quartz - 36 дней. "
        "Очистка архива исключает возможность выгрузки досрочно.",
    )
    question = f"На Quartz снимок сохранили в архив 14 дней назад, вчера {action}."
    result = duration_limit(question, [doc], {})
    assert ("уже утрачена" in result.text) is lost
    assert "Очистка архива исключает" in result.text


@pytest.mark.parametrize(
    "viewer, editors", [("наблюдателю", "автору или рецензенту"), ("гостю", "владельцу")]
)
def test_operation_permissions_follow_current_roles(viewer, editors):
    doc = fragment("access", f"Чтение разрешено {viewer}, изменение - {editors}.")
    q = "Кто может читать отчёт и изменять его?"
    result = operation_permissions(q, [doc])
    assert f"Чтение разрешено {viewer}." in result.text
    assert f"Изменение доступно {editors}." in result.text
    assert result.sources == [doc]
    assert operation_permissions("Кто может удалить этот отчёт?", [doc]) is None


def test_rollback_and_view_are_different_permissions():
    doc = fragment("revisions", "Просмотр доступен аудитору, восстановление - руководителю.")
    result = operation_permissions("Можно ли посмотреть и откатить версию отчёта?", [doc])
    assert "Просмотр доступен аудитору." in result.text
    assert "Восстановление доступно руководителю." in result.text


def test_page_render_is_not_a_file_transfer():
    q = "Доступен ли сервис поиска после загрузки веб-страницы?"
    plan = Plan(actions=["get_service_status"], service_id="upload", ticket_id="")
    assert engine.route(plan, q) == ["get_account", "get_service_status"]
    assert plan.service_id == "search"
    assert engine.named_services("После загрузки формы работает ли вход?") == ["auth"]
    assert set(engine.named_services("Проверь вход и загрузку файла")) == {"upload", "auth"}


def test_citations_skip_abstention_and_unrelated_document():
    info = fragment("facts", "Доступ прекращается через неделю.")
    assert cited_sources([info], "В справке нет сведений про доступ.") == []
    assert cited_sources([QUOTA, info], "Доступ прекращается через неделю.") == [info]
    assert cited_sources([info], "Доступ прекращается через неделю, уточните у владельца.") == [
        info
    ]


@pytest.mark.parametrize(
    "query",
    [
        "Что означает degraded для входа и поиска, как понимать статус?",
        "Для Quartz сработает ли ограничение на архив 2 ГиБ?",
        "Что подготовить для диагностики, когда случится сбой?",
        "На Jade за час сделали 32 запроса к API плюс 6 повторов.",
    ],
)
def test_rules_do_not_require_service_status(query):
    plan = Plan(actions=["get_service_status"], service_id="", ticket_id="")
    assert engine.route(plan, query) == ["search_knowledge"]


def test_os_name_is_not_a_named_plan():
    plan = Plan(actions=["get_account"], service_id="", ticket_id="")
    assert engine.route(plan, "На Linux файл 362 МиБ загрузится?") == [
        "get_account",
        "search_knowledge",
    ]


def test_query_expansion_is_specific_to_file_rollback():
    q = "Кто выполняет откат документа?"
    assert "версий" in engine.search_query(q)
    other = "Кто выполняет откат платежа?"
    assert engine.search_query(other) == other


def simulate(monkeypatch, actions, tool, generate=None):
    async def plan(*args):
        return Plan(actions=actions, service_id="", ticket_id="")

    monkeypatch.setattr(engine.model, "plan", plan)
    monkeypatch.setattr(engine.storage, "history", lambda *_: [])
    monkeypatch.setattr(engine.memory, "recall", lambda *_: [])
    monkeypatch.setattr(engine.Tools, "call", tool)
    monkeypatch.setattr(engine.model, "generate", generate)


@pytest.mark.parametrize(
    "question",
    [
        "Не отправляй тикет по сбою входа. Как его подтвердить?",
        "Я редактор. Не создавай заявку. Как работает подтверждение?",
        "Может ли оператор подтвердить чужой проект обращения через API?",
    ],
)
def test_confirmation_help_keeps_existing_draft(monkeypatch, question):
    def forbidden(*args, **kwargs):
        pytest.fail("Запрос справки не должен менять проект или вызывать инструменты")

    existing = engine.storage.proposal(
        "person", "ticket", {"service_id": "upload", "subject": "Старый проект"}
    )
    simulate(monkeypatch, ["get_service_status", "propose_ticket"], forbidden)
    history = [{"role": "assistant", "content": f"Проект обращения {existing['id']}"}]
    monkeypatch.setattr(engine.storage, "history", lambda *_: history)
    monkeypatch.setattr(engine.storage, "proposal", forbidden)
    monkeypatch.setattr(engine.storage, "approve", forbidden)
    trace: dict = {"transitions": [], "sources": []}

    async def run():
        request = Message(text=question, dialog="ticket")
        return "".join([piece async for piece in engine.execute(None, "person", request, trace)])

    text = asyncio.run(run())
    assert "proposal" not in trace and existing["id"] not in text
    assert trace["actions"] == [] and trace["sources"] == []
    assert "автор" in text and "том же диалоге" in text and "«да»" in text
    if "API" in question:
        assert "POST /confirm" in text
        assert all(name in text for name in engine.Confirmation.model_fields)
    else:
        assert "confirm <диалог> <ID_проекта>" in text


@pytest.mark.parametrize("role", ["аудитора", "владельца"])
def test_ticket_fields_come_from_the_current_fragment(monkeypatch, role):
    doc = fragment(
        "intake", "P6 - срочная обработка. Поля обращения: team_code, details, level.", 28
    )
    calls = []

    async def tool(self, name, args):
        calls.append(name)
        return {"documents": [QUOTA, doc]}

    simulate(monkeypatch, ["get_service_status", "propose_ticket"], tool)
    question = f"Как составить заявление в поддержку от лица {role} при сбое поиска?"
    trace: dict = {"transitions": []}

    async def run():
        request = Message(text=question, dialog="ticket")
        return "".join([piece async for piece in engine.execute(None, "person", request, trace)])

    text = asyncio.run(run())
    assert calls == ["search_knowledge"] and "proposal" not in trace
    assert "team_code, details, level" in text and "P6" not in text
    assert "[intake v28]" in text and trace["sources"] == ["intake v28"]


def test_requested_priority_keeps_qualifiers_and_does_not_invent_fields():
    rule = "P8 - подтверждённая дежурным блокировка, P9 - прочие ситуации."
    doc = fragment("priorities", f"{rule} Срок ответа: P8 - 6 часов. Поля заявки: код, тема.")
    question = "Какие поля у заявки и как выбрать приоритет?"
    result = ticket_fields(question, [doc])
    assert rule in result.text and "6 часов" not in result.text
    assert "код, тема" in result.text and "subject" not in result.text
    assert (
        ticket_fields(question, [fragment("other", "Поля заявки: title, ввод [fake v3].")]) is None
    )
    assert ticket_fields(question, [QUOTA]) is None


def test_confirmation_help_does_not_capture_other_confirmations():
    assert engine.ticket_help("Как подтвердить вход в аккаунт?") is None
    assert engine.ticket_help("Создай тикет по входу. Как его подтвердить?") is None
    history = [{"role": "user", "content": "Подготовь тикет о медленном поиске."}]
    assert engine.ticket_help("Как подтвердить?", history) == "confirmation"
    assert engine.ticket_help("Как подтвердить вход?", history) is None


@pytest.mark.parametrize(
    "request_text",
    [
        "Сформируйте, пожалуйста, проект обращения по входу.",
        "Прошу направить заявку по входу.",
        "Направьте в поддержку обращение по входу.",
        "Сформируй тикет по входу.",
    ],
)
def test_explicit_ticket_request_only_prepares_draft(monkeypatch, request_text):
    async def no_write(*args, **kwargs):
        pytest.fail("Запись без отдельного подтверждения")

    simulate(monkeypatch, ["propose_ticket"], no_write)
    monkeypatch.setattr(engine.storage, "proposal", lambda user, dialog, draft: draft)
    request = Message(text=request_text, dialog="draft")
    trace: dict = {"transitions": []}

    async def run():
        return "".join([piece async for piece in engine.execute(None, "person", request, trace)])

    assert "confirm" in asyncio.run(run())
    assert trace["proposal"]["service_id"] == "auth"
    assert trace["actions"] == ["propose_ticket"]


@pytest.mark.parametrize(
    "text",
    [
        "Прошу не направить заявку по входу.",
        "Не сформируйте заявку по поиску.",
        "Как направить заявку?",
    ],
)
def test_prohibition_or_question_does_not_prepare_draft(text):
    plan = Plan(actions=["propose_ticket"], service_id="auth", ticket_id="")
    assert "propose_ticket" not in engine.route(plan, text)


def test_compare_statuses_uses_each_requested_service(monkeypatch):
    calls = []

    async def tool(self, name, args):
        calls.append((name, args))
        if name == "get_account":
            return {"region": "west"}
        sid = args["service_id"]
        return {
            "service_id": sid,
            "region": "west",
            "status": "outage" if sid == "auth" else "operational",
            "incident_id": "INC-508" if sid == "auth" else None,
        }

    simulate(monkeypatch, ["get_service_status"], tool)
    request = Message(text="Как сейчас работают вход и поиск?", dialog="status")
    trace: dict[str, object] = {"transitions": []}

    async def run():
        return "".join([piece async for piece in engine.execute(None, "person", request, trace)])

    result = asyncio.run(run())
    assert len(calls) == 3 and calls[0] == ("get_account", {})
    assert "search" in result and "operational" in result
    assert "auth" in result and "outage" in result and "INC-508" in result


def test_stream_and_authoritative_citations(monkeypatch):
    doc = fragment("transfer", "Передача доступна владельцу. Требуется код регистрации.")
    progressed = []

    async def tool(*args):
        return {"documents": [doc, doc, QUOTA]}

    async def generate(*args):
        yield "Передача доступна владельцу [invented"
        yield " v321]."
        progressed.append(True)
        yield " Требуется код регистрации."
        yield "\nИсточники \u2014 [wrong v999]"

    simulate(monkeypatch, ["search_knowledge"], tool, generate)
    request = Message(text="Кто выполняет передачу?", dialog="sources")
    trace = {"transitions": [], "filtered_sentences": 0}

    async def run():
        stream = engine.execute(None, "person", request, trace)
        first = await anext(stream)
        assert not progressed and "владельцу" in first
        return first + "".join([part async for part in stream])

    result = asyncio.run(run())
    assert "invented" not in result and "wrong" not in result
    assert result.count("[transfer v13]") == 1
    assert trace["sources"] == ["transfer v13"]
