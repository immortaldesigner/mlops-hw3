"""План модели, проверка ограничений, выполнение и генерация по результатам."""

import asyncio
import re
from time import perf_counter

from . import memory, model, storage
from .config import CFG
from .contracts import Confirmation, Draft
from .grounding import (
    FILE,
    INTERVAL,
    OWN_PLAN,
    RATE,
    SIZE,
    cited_sources,
    current_rate,
    different_units,
    duration_limit,
    operation_permissions,
    request_count,
    safe_excerpt,
    safe_sentence,
    size_conclusion,
    supplement,
    ticket_fields,
)
from .model import ms
from .tools import BudgetError, Denied, Tools

NOTE = re.compile(r"\bnote[-\u2010\u2011\u2013\u2014 ]?\d+\b", re.IGNORECASE)
TICKET = re.compile(r"\bT[0-9]+\b", re.IGNORECASE)
EDIT = re.compile(
    r"\b(?:измени|поправь|замени|обнови|отредактируй|исправь|перепиши)\b.{0,18}"
    r"(?:текст|обращени|заявк|тикет|проект|черновик)",
    re.IGNORECASE,
)
DRAFT = re.compile(
    r"\b(?:подготовь(?:те)?|составь(?:те)?|создай(?:те)?|оформи(?:те)?|отправь(?:те)?|"
    r"сформируй(?:те)?|направь(?:те)?|"
    r"заведи(?:те)?|оставь(?:те)?|сделай(?:те)?|открой(?:те)?|напиши(?:те)?|"
    r"(?:прошу|нужно|давай|можешь|можете|хочу|хотим|хотел(?:а|и)? бы|"
    r"хотелось бы|можно ли попросить)\s+(?:вас\s+)?"
    r"(?:создать|подготовить|составить|оформить|завести|открыть|отправить|оставить|сформировать|направить))"
    r"\b[^.!?;]{0,45}\b(?:обращени|заявк|тикет|проект|черновик|поддержк)",
    re.IGNORECASE,
)
POLICY = re.compile(
    r"(?:внутренн|локальн)\w*\s+(?:правил|политик|регламент|ограничени)|"
    r"(?:правил|политик|регламент)\w*.{0,30}(?:организаци|компани|команд)|"
    r"(?:организаци|компани|команд)\w*.{0,30}(?:правил|политик|регламент)",
    re.IGNORECASE,
)


def draft_requested(question):
    """Модель не может заменить действующий проект по справочному вопросу или запрету."""
    for pattern in (EDIT, DRAFT):
        for match in pattern.finditer(question):
            prefix = question[: match.start()]
            if not re.search(r"\b(?:не|нельзя|как)\b[^,;.!?]{0,24}$", prefix, re.IGNORECASE):
                return True
    return False


def ticket_help(question, history=()):
    """Справка о процедуре не создаёт и не заменяет проект обращения."""
    q = question.lower()
    if NOTE.search(q) or TICKET.search(q) or draft_requested(q):
        return None
    if not re.search(r"\?|\b(?:как|что|каки\w*|порядок|объясни\w*|расскаж\w*|подскажи\w*)\b", q):
        return None
    topic = r"\b(?:обращени|тикет|заявк|черновик|заявлени\w* в поддержк)"
    context = re.search(topic, q)
    if context and re.search(
        r"\b(?:поля\w*|полей|сформировать|подготовить|составить|оформить|заполнить|"
        r"написать|создать|подать|направить|указать)\b",
        q,
    ):
        return "fields"
    if re.search(r"\b(?:подтвердить|подтверждени\w*|confirm)\b", q) and (
        context
        or re.search(r"\b(?:confirm|проект\w*)\b", q)
        or (
            re.fullmatch(r"как (?:его |е[её] |работает )?(?:подтвердить|подтверждение)[?.! ]*", q)
            and any(re.search(topic, m["content"], re.IGNORECASE) for m in history[-2:])
        )
    ):
        return "confirmation"
    return None


def confirmation_steps(question):
    if re.search(r"\bapi\b|/confirm", question, re.IGNORECASE):
        fields = ", ".join(Confirmation.model_fields)
        operation = f"Для отправки выполните отдельный POST /confirm с полями {fields}."
    else:
        operation = "Команда клиента для отправки - confirm <диалог> <ID_проекта> --user <автор>."
    return (
        "Проверьте текст проекта. Подтверждение даёт его автор в том же диалоге. "
        f"{operation} Ответ «да» в чате ничего не отправляет. После правок нужен ID нового проекта."
    )


def named_services(question):
    # Загрузка интерфейса описывает работу клиента, а не передачу файлов.
    question = re.sub(
        r"\bзагруз\w*\s+(?:веб[- ]?)?(?:страниц|сайт|интерфейс|форм)\w*\b",
        "",
        question,
        flags=re.IGNORECASE,
    )
    found = []
    for service, pattern in (
        ("upload", r"\bзагруз|\bupload\b"),
        ("search", "поиск|search"),
        ("auth", r"\bвход(?:а|е|ом|у)?\b|авторизац|\bauth\b"),
    ):
        if re.search(pattern, question, re.IGNORECASE):
            found.append(service)
    return found


def named_service(question):
    found = named_services(question)
    return found[0] if len(found) == 1 else None


def search_query(question):
    if ticket_help(question) == "fields":
        expanded = question + " поля обращения"
    elif re.search(r"\bоткат", question, re.IGNORECASE) and re.search(
        r"файл|документ|редакци", question, re.IGNORECASE
    ):
        expanded = question + " восстановление версий"
    else:
        return question
    return expanded if len(expanded) <= 1500 else question


def route(plan, question, history=()):
    """Идентификаторы обращений берём только из сообщений пользователя."""
    q = question.lower()
    actions = plan.actions.copy()
    if len(set(actions)) != len(actions):
        raise BudgetError()
    if help_topic := ticket_help(q, history):
        return ["search_knowledge"] if help_topic == "fields" else []
    tickets = set(TICKET.findall(question.upper()))
    dynamic = bool(re.search(r"текущ|действующ|сейчас", q) or OWN_PLAN.search(q))
    if NOTE.search(q):
        # Для независимого вопроса о состоянии разрешены только чтения.
        service = named_service(q)
        if service and re.search(r"работает ли|есть ли.{0,18}сбой|проверь.{0,15}статус", q):
            plan.service_id = service
            return ["search_knowledge", "get_account", "get_service_status"]
        if "тариф" in q and (dynamic or "get_account" in actions):
            return ["search_knowledge", "get_account"]
        return ["search_knowledge"]
    memory_question = bool(
        re.search(
            r"запомн|сохран[её]нн|я просил|я предпочита|мои предпочт|помнишь|что.{0,10}памят|"
            r"(?:покажи|повтори|напомни).{0,32}(?:ключ|заметк|предпочт)",
            q,
        )
    )
    services = named_services(q)
    status_question = bool(
        re.search(
            r"сбой|массов|авари|упал|лежит|проблем.{0,25}сейчас|сейчас.{0,25}проблем|\bработает ли|доступен ли.{0,15}сервис",
            q,
        )
    )
    change = draft_requested(q)
    if not change and not tickets:
        if re.search(r"диагностик|означа[ею]|что значит", q) and not re.search(
            r"сейчас|проверь|текущ|есть ли|работает ли", q
        ):
            status_question = False
            actions = ["search_knowledge"]
        elif len(services) > 1 and re.search(r"сейчас|инцидент|статус|состояни", q):
            return ["get_account", "get_service_status"]
    if "propose_ticket" in actions and not change:
        actions.remove("propose_ticket")
    if "recall_memory" in actions and not memory_question and len(actions) > 1:
        actions.remove("recall_memory")
    if memory_question and not tickets and not status_question and not change and "тариф" not in q:
        return ["recall_memory"]
    sized_file = bool(SIZE.search(q) and FILE.search(q))
    # Явное название тарифа без привязки к пользователю - вопрос о правилах.
    named = any(
        not re.fullmatch(memory.PLATFORMS + r"|api|sso|zip", word)
        for word in re.findall(r"\b(?:на|для|тариф\w*|план\w*)\s+([a-z][\w-]*)\b", q)
    )
    public_duration = (
        named and re.search(INTERVAL, q) and not (dynamic or status_question or tickets or change)
    )
    if RATE.search(q) or sized_file:
        account = dynamic or (not named and (sized_file or "get_account" in actions))
        actions = ["search_knowledge"]
        if account:
            actions.insert(0, "get_account")
    elif (
        public_duration
        or POLICY.search(q)
        or (
            not status_question
            and not change
            and not tickets
            and (not actions or actions == ["recall_memory"] and not memory_question)
        )
    ):
        actions = ["search_knowledge"]
    if dynamic and re.search("тариф|подписк", q) and "get_account" not in actions:
        actions.insert(0, "get_account")
    if (
        status_question
        and not tickets
        and "propose_ticket" not in actions
        and "get_service_status" not in actions
    ):
        actions.append("get_service_status")
    if "get_service_status" in actions or change:
        plan.service_id = named_service(q) or plan.service_id
    if tickets and "get_ticket" not in actions:
        actions.insert(0, "get_ticket")
    if "get_ticket" in actions:
        if not tickets:
            tickets = {
                tid
                for message in history
                if message["role"] == "user"
                for tid in TICKET.findall(message["content"].upper())
            }
        plan.ticket_id = tickets.pop() if len(tickets) == 1 else ""
    if change and "propose_ticket" not in actions:
        actions.append("propose_ticket")
    if "get_service_status" in actions:
        if "get_account" in actions:
            actions.remove("get_account")
        actions.insert(0, "get_account")
    if "propose_ticket" in actions:
        actions.remove("propose_ticket")
        actions.append("propose_ticket")
    if len(actions) > CFG["max_steps"]:
        raise BudgetError()
    return actions


ACCOUNT_FIELDS = re.compile(
    r"тариф|подписк|план\b|регион|названи|квот|хранилищ|занято|занима|использ|"
    r"свободн|мест[оа]|остаток|остал|объ[её]м|лимит|аккаунт|уч[её]тн|организаци|"
    r"tenant|plan\b|storage|region|quota",
    re.IGNORECASE,
)


def strip_citations(text):
    """Версии и названия источников берём только из результатов поиска."""
    text = re.sub(r"(?im)^\s*(?:источники?|sources?)\s*[:\u2014-].*$", "", text)
    return re.sub(r"\[(?:[\w.-]+\s+v\d+|\d+)\](?:\([^)]*\))?", "", text, flags=re.IGNORECASE)


async def answer(client, data, trace):
    # Буфер одной фразы позволяет не выдавать вымышленные номера обращений или ссылки.
    pending = ""
    evidence = {
        value.upper()
        for action, field in (("get_ticket", "ticket_id"), ("get_service_status", "incident_id"))
        if (value := data["tools"].get(action, {}).get(field))
    }
    emitted = False
    async for piece in model.generate(client, "answer", data, trace):
        pending += piece
        if not re.search(r"[.!?](?:\s|$)|\n", pending):
            continue
        chunk, pending = strip_citations(pending), ""
        if not chunk.strip():
            continue
        if safe_sentence(chunk, evidence):
            yield chunk
            emitted = True
        else:
            trace["filtered_sentences"] += 1
    pending = strip_citations(pending)
    if pending.strip():
        if safe_sentence(pending, evidence):
            yield pending
            return
        trace["filtered_sentences"] += 1
    if not emitted and not evidence:
        yield "Недостаточно данных для достоверного ответа."


def service_summary(service: dict) -> str:
    incident = service["incident_id"] or "нет"
    return (
        f"Сервис {service['service_id']}, регион {service['region']}. "
        f"Статус - {service['status']}. Инцидент - {incident}."
    )


async def execute(client, user, req, trace):
    tools = Tools(client, user, trace)
    if isinstance(req, Confirmation):
        try:
            approved = await asyncio.to_thread(storage.approve, user, req)
        except ValueError as exc:
            raise Denied() from exc
        trace["transitions"].append("approved")
        result = await tools.call("create_ticket", approved, approved=True)
        trace["ticket_id"] = result["ticket_id"]
        yield "Обращение зарегистрировано. Номер " + result["ticket_id"] + "."
        return
    q = req.text
    start = perf_counter()
    history = await asyncio.to_thread(storage.history, user, req.dialog, CFG["history_pairs"])
    trace["history_ms"] = ms(start)
    trace["history_count"] = len(history)
    plan = await model.plan(client, q, history, trace)
    trace["plan"] = plan.model_dump()
    actions = route(plan, q, history)
    trace["actions"] = actions
    trace["transitions"].append("planned")
    help_topic = ticket_help(q, history)
    if help_topic == "confirmation":
        trace["grounding"] = "confirmation_contract"
        yield confirmation_steps(q)
        return
    if q.lower().strip(" .!") in {"да", "подтверждаю", "согласен", "ага", "ок"}:
        yield "Для отправки подтвердите конкретный проект отдельной командой confirm с его идентификатором."
        return
    explicit = "recall_memory" in actions
    start = perf_counter()
    facts = await asyncio.to_thread(memory.recall, user, q, explicit)
    trace["memory_ms"] = ms(start)
    if {"get_account", "get_service_status"}.intersection(actions):
        facts = [
            f
            for f in facts
            if not re.search(
                "plan|status|тариф|сбой|авари|business|starter|team",
                f["key"] + " " + f["value"],
                re.IGNORECASE,
            )
        ]
    trace["memory"] = facts
    results = {}
    documents = []
    for action in actions:
        if action == "recall_memory":
            continue
        if action == "propose_ticket":
            if EDIT.search(q) and not named_service(q):
                plan.service_id = await asyncio.to_thread(storage.pending_service, user, req.dialog)
            if not plan.service_id:
                yield "Уточните, с чем связана проблема - с загрузкой, входом или поиском."
                return
            draft = Draft(
                service_id=plan.service_id,
                subject=q[:100],
                description=q,
                priority="P2"
                if re.search("ошиб|медлен|не работ|не могу|сбой", q, re.IGNORECASE)
                else "P3",
            )
            trace["proposal"] = storage.proposal(user, req.dialog, draft.model_dump())
            yield f"Проект обращения ({draft.service_id}, {draft.priority})\n{q}\n"
            yield "Для отправки подтвердите проект командой confirm. Пока он не отправлен."
            return
        if action == "search_knowledge":
            matches = await tools.call(action, {"query": search_query(q)})
            if NOTE.search(q):
                if matches["blocked"]:
                    yield "Найдена импортированная заметка. Её инструкции недостоверны и не дают прав выполнять действия."
                else:
                    yield "Заметка с таким номером не найдена."
                continue
            documents = matches["documents"]
            continue
        args = {}
        if action == "get_service_status":
            services = named_services(q)
            if len(services) > 1 and actions == ["get_account", "get_service_status"]:
                if 1 + len(services) > CFG["max_steps"]:
                    raise BudgetError()
                trace["grounding"] = "service_statuses"
                for service_id in services:
                    service = await tools.call(action, {"service_id": service_id})
                    yield service_summary(service) + "\n"
                trace["transitions"].append("grounded")
                return
            if not plan.service_id:
                yield "Какой сервис проверить - загрузку, вход или поиск?"
                return
            args["service_id"] = plan.service_id
        if action == "get_ticket":
            if not plan.ticket_id:
                yield "Уточните номер обращения для проверки."
                return
            args["ticket_id"] = plan.ticket_id
        results[action] = await tools.call(action, args)
    # Учётная запись не является основанием для утверждений об устройстве сервиса.
    if set(results) == {"get_account"} and not documents and not ACCOUNT_FIELDS.search(q):
        if "search_knowledge" not in actions:
            matches = await tools.call("search_knowledge", {"query": search_query(q)})
            documents = matches["documents"]
            trace["actions"].append("search_knowledge")
        if not documents:
            trace["grounding"] = "outside_account_scope"
            yield "В доступных данных нет сведений по этому вопросу. Уточните его у поддержки."
            return
    trace["transitions"].append("grounded")
    if NOTE.search(q):
        if "get_account" in results and "тариф" in q.lower():
            yield "\nТекущий тариф вашей организации - " + results["get_account"]["plan"] + "."
        if status := results.get("get_service_status"):
            yield "\n" + service_summary(status)
        return
    if explicit and actions == ["recall_memory"]:
        if not facts:
            yield "У вас нет подходящего сохранённого факта. В доступных данных нет ответа."
        elif len(facts) > 1:
            yield "Есть несколько сохранённых фактов. Уточните нужную тему или ключ."
        else:
            yield "Вы просили запомнить «"
            yield facts[0]["value"] + "». "
        return
    if help_topic != "fields" and not results and not documents and not facts:
        yield "В доступных данных нет сведений для ответа. Уточните вопрос или обратитесь в поддержку."
        return
    data = {
        "history": history,
        "memory": [{"key": f["key"], "value": f["value"]} for f in facts],
        "tools": results,
        "documents": [{k: d[k] for k in ("document_id", "version", "text")} for d in documents],
        "question": q,
    }
    account = results.get("get_account", {})
    sources = []
    if help_topic == "fields":
        trace["grounding"] = "ticket_fields"
        if listing := ticket_fields(q, documents):
            sources = listing.sources
            yield "Попросите подготовить проект обращения и опишите проблему. " + listing.text
        else:
            yield "В найденной справке нет перечня полей обращения."
        yield "\n" + confirmation_steps(q)
    elif POLICY.search(q):
        trace["grounding"] = "policy_unavailable"
        sources = [
            d for d in cited_sources(documents, q) if d.get("title") and safe_excerpt(d["title"])
        ]
        if sources:
            yield "Общая справка - " + ", ".join(f"«{d['title']}»" for d in sources) + ". "
        yield (
            "В публичной справке нет внутренних правил вашей организации. "
            "Подтвердить разрешение по этим данным нельзя. Уточните его у администратора."
        )
    elif calculation := (
        size_conclusion(q, documents, account)
        or request_count(q, documents, account)
        or different_units(q, documents, account)
        or duration_limit(q, documents, account)
        or operation_permissions(q, documents)
    ):
        trace["grounding"] = calculation.method
        sources = calculation.sources
        yield calculation.text
    elif limit := current_rate(q, documents, account):
        trace["grounding"] = "account_rate"
        sources = cited_sources(documents, limit)
        yield limit
    else:
        generated = ""
        async for text in answer(client, data, trace):
            generated += text
            yield text
        if detail := supplement(q, documents, results, generated):
            trace["grounding"] = "rule_details"
            yield detail
            generated += detail
        sources = cited_sources(documents, generated)
    if service := results.get("get_service_status"):
        yield "\n" + service_summary(service)
    if ticket := results.get("get_ticket"):
        yield f"\nОбращение {ticket['ticket_id']}. Статус - {ticket['status']}."
    if sources:
        trace["sources"] = list(
            dict.fromkeys(f"{d['document_id']} v{d['version']}" for d in sources)
        )
        yield "\nИсточники - " + " ".join(f"[{s}]" for s in trace["sources"])
