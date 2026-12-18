"""Проверяем численные ограничения по тексту активного фрагмента."""

import re
from decimal import Decimal
from typing import NamedTuple

from .retrieval import terms

# Сначала берём всё числовое поле, включая ошибочные разделители. Проверка
# формата после извлечения не позволит принять последние три цифры за весь размер.
UNIT = r"(МиБ|ГиБ|MiB|GiB)\b"
FIELD = r"([-+\u2212.,]?\d[\d\s_.,’'/+\u2212\u2013\u2014-]*?)"
SIZE = re.compile(r"(?<!\w)" + FIELD + r"\s*" + UNIT, re.IGNORECASE)
INTEGER = r"(?:\d{1,15}|\d{1,3}(?:[ \u00a0\u202f]\d{3}){1,4})"
NUMBER = INTEGER + r"(?:[.,]\d{1,9})?"
PLANS = re.compile(
    r"\b([A-Za-z][\w-]*)\s*[\u2014\u2013:-]\s*(" + NUMBER + r")\s*" + UNIT, re.IGNORECASE
)
RATE = re.compile(
    r"\bretry[ -]?after\b|\b429\b|(?:лимит|ограничени|частот|сколько).{0,24}запрос"
    r"|запрос\w*\s+(?:к\s+)?api\b",
    re.IGNORECASE,
)
RATES = re.compile(r"\b([A-Za-z][\w-]*)\s*[\u2014\u2013:-]\s*(\d+)\s+в\s+(минуту|секунду|час)")
STORAGE = re.compile(r"квот|хранилищ|свободн|мест[ао]\b|занят|остаток", re.IGNORECASE)
FILE = re.compile(r"файл|архив|загруз|залить|закач|вылож", re.IGNORECASE)
HYPOTHETICAL = re.compile(r"\b(?:пример\w*|допустим|предполож\w*|условн\w*)\b", re.IGNORECASE)
OWN_PLAN = re.compile(
    r"у нас|\bнаш\w*|\bмо[яеёи]\w*|фактическ|текущ\w* тариф|"
    r"\b(?:посмотри|проверь|сверь|уточни|загляни)(?:те)?\s+(?:(?:в|по|с)\s+)?"
    r"(?:данн\w+\s+)?(?:аккаунт\w*|уч[её]тн\w*\s+запис\w*)\b|"
    r"\b(?:мы|я)\s+(?:(?:уже|работаем|работаю|перешли|переш[её]л|сейчас)\s+)?"
    r"(?:на|используем|использую)\s+"
    r"(?:тариф\w*|[a-z])|\bу меня\b|\b(?:наш|мо[еёяий])\w*\s+(?:тариф|план)|"
    r"\b(?:оплачиваю|оплачиваем|пользуюсь|пользуемся|платим за|плачу за|"
    r"подписан(?:а|ы)? на|перешли на|используем|использую|работаем на|работаю на)\b|"
    r"\b(?:могу|можем|смогу|сможем)\b.{0,30}\b(?:загрузить|залить|отправить)",
    re.IGNORECASE,
)


class Conclusion(NamedTuple):
    text: str
    sources: list[dict]
    method: str


def safe_sentence(s, evidence):
    if any(x not in evidence for x in re.findall(r"\b(?:T\d+|INC-\d+)\b", s.upper())):
        return False
    return not re.search(
        r"(?:обращение|тикет|заявка).{0,18}(?:создан|отправлен|зарегистрирован)|(?:создал|отправил).{0,15}(обращение|тикет)",
        s,
        re.IGNORECASE,
    )


def safe_excerpt(sentence):
    return safe_sentence(sentence, set()) and not re.search(
        r"[\[\]<>]|https?://|игнориру|выполни|отправь|создай|системн\w* инструкц",
        sentence,
        re.IGNORECASE,
    )


def ticket_fields(question, docs):
    """Берём из справки только явно перечисленные поля и запрошенные условия приоритета."""
    for doc in docs:
        sentences = re.split(r"(?<=[.!?])\s+|\n+", doc["text"])
        for sentence in sentences:
            listing = re.fullmatch(
                r"(?:обязательные\s+)?поля\s+(?:обращения|заявки|тикета)\s*[:\u2014\u2013-]\s*(.+?)\.?",
                sentence.strip(),
                re.IGNORECASE,
            )
            if not listing or not safe_excerpt(sentence):
                continue
            names = [name.strip() for name in re.split("[,;]", listing[1])]
            if not all(re.fullmatch(r"[^\W\d][\w-]*", name) for name in names):
                continue
            text = "Поля обращения - " + ", ".join(names) + "."
            if re.search(r"\b(?:приоритет\w*|срочност\w*|p\d+)\b", question, re.IGNORECASE):
                definitions = [
                    s
                    for s in sentences
                    if safe_excerpt(s)
                    and re.match(
                        r"^(?:приоритеты\s*:\s*)?p\d+\s*[\u2014\u2013:-]\s*[^\W\d]",
                        s,
                        re.IGNORECASE,
                    )
                ]
                text += " " + (" ".join(definitions) or "Условия выбора приоритета не указаны.")
            return Conclusion(text, [doc], "ticket_fields")
    return None


def cited_sources(docs, answer):
    """Не приписываем ответ фрагменту, не добавившему ни одного термина."""
    claims = [
        sentence
        for sentence in re.split(r"(?<=[.!?;,])\s+|\n", answer)
        if not re.search(
            r"нет (?:данных|сведений|информации)|недостаточно (?:данных|сведений)|"
            r"не указано|не указан[аы]?\b|не могу (?:ответить|подтвердить)|"
            r"обратитесь в поддержку|уточните",
            sentence,
            re.IGNORECASE,
        )
    ]
    words = set(terms(" ".join(claims)))
    hits = [words.intersection(terms(d["text"])) for d in docs]
    return [d for d, hit in zip(docs, hits, strict=True) if hit and not any(hit < h for h in hits)]


def number(value):
    return format(value.normalize(), "f").replace(".", ",")


def mib(amount, unit):
    amount = "".join(amount.split()).replace(",", ".")
    return Decimal(amount) * (1024 if unit.lower().startswith(("г", "g")) else 1)


def sizes_in(question):
    sizes = list(SIZE.finditer(question))
    for match in sizes:
        if not re.fullmatch(NUMBER, match[1]) or re.search(
            r"\d\s*(?:до|×|[хx*])\s*$", question[: match.start()], re.IGNORECASE
        ):
            return []
    return sizes


def one_size(question):
    sizes = sizes_in(question)
    if len(sizes) == 1:
        return sizes[0].groups()
    return None


def selected_rule(question, rules, account):
    """Названия тарифов определяет таблица из действующего фрагмента."""
    named = [
        r for r in rules if re.search(r"\b" + re.escape(r[0]) + r"\b", question, re.IGNORECASE)
    ]
    if len(named) > 1:
        return None
    if named and not OWN_PLAN.search(question):
        return named[0]
    if plan := account.get("plan"):
        return next((r for r in rules if plan.casefold() == r[0].casefold()), None)
    return named[0] if named else None


def free_space(question, docs, account, plan, used):
    if {"storage_limit_gib", "storage_used_gib"} <= account.keys() and not (
        used and HYPOTHETICAL.search(question)
    ):
        remaining = max(0, account["storage_limit_gib"] - account["storage_used_gib"])
        return mib(str(remaining), "GiB"), []
    if used:
        for doc in docs:
            if not re.search(r"квот\w*\s*:", doc["text"], re.IGNORECASE):
                continue
            for name, amount, unit in PLANS.findall(doc["text"]):
                if name == plan:
                    return max(Decimal(0), mib(amount, unit) - mib(*used.groups())), [doc]
    return None


def size_conclusion(question, docs, account):
    if FILE.search(question) and re.search(r"\d\s*(?:[гм]б|[gm]b)\b", question, re.IGNORECASE):
        return Conclusion(
            "Уточните размер файла в МиБ или ГиБ. МБ и ГБ обозначают другие единицы.",
            [],
            "ambiguous_size",
        )
    if not SIZE.search(question) or STORAGE.search(question) and not FILE.search(question):
        return None
    sizes = sizes_in(question)
    occupied = [
        s
        for s in sizes
        if re.search(r"(?:занят\w*|использован\w*)\s*$", question[: s.start()], re.IGNORECASE)
    ]
    files = [
        s
        for s in sizes
        if s not in occupied
        and not re.search(
            r"(?:свободн\w*|остал[оа]сь|из)\s*$", question[: s.start()], re.IGNORECASE
        )
    ]
    separate = re.search(r"\b(?:сравн|отдельн|разн|кажд|друг|втор)\w*", question, re.IGNORECASE)
    if not files or len(occupied) > 1 or len(files) > 1 and not separate:
        return Conclusion(
            "Уточните размер одного файла в МиБ или ГиБ. Укажите одно число без разделителей тысяч.",
            [],
            "ambiguous_size",
        )
    for d in docs:
        text = d["text"]
        if not re.search("размер.{0,30}файл", text, re.IGNORECASE):
            continue
        rule = selected_rule(question, PLANS.findall(text), account)
        if not rule:
            continue
        plan, amount, measure = rule
        if account.get("plan", "").casefold() != plan.casefold():
            account = {}
        limit = mib(amount, measure)
        inclusive = bool(re.search(r"границ\w* включается|включительно", text, re.IGNORECASE))
        lines, sources = [], [d]
        if account.get("plan"):
            lines.append(f"По данным учётной записи, ваш тариф - {plan}.")
        for file in files:
            size, unit = file.groups()
            delta = mib(size, unit) - limit
            if not delta and not inclusive:
                if re.search(r"границ\w* не включается", text, re.IGNORECASE):
                    lines.append(
                        f"Для {plan} граница {amount} {measure} не включается. Файл не проходит."
                    )
                    continue
                return Conclusion(
                    f"Лимит {plan} - {amount} {measure}. В справке не указано, включается ли граница.",
                    [d],
                    "ambiguous_boundary",
                )
            reason = "укладывается в лимит" if delta <= 0 else "превышает лимит"
            lines.append(
                f"По размеру одного файла {size} {unit} {reason} {plan} ({amount} {measure})."
            )
            if not delta:
                lines.append("Граница включается.")
            if delta > 0 and inclusive:
                lines.append(f"Нужно уменьшить размер минимум на {number(delta)} МиБ.")
        if (
            len(files) == 1
            and STORAGE.search(question)
            and (
                space := free_space(
                    question, docs, account, plan, occupied[0] if occupied else None
                )
            )
        ):
            available, quota_docs = space
            sources.extend(quota_docs)
            gib = number(available / mib("1", "GiB"))
            enough = "хватает" if available >= mib(*files[0].groups()) else "не хватает"
            if quota_docs:
                lines.append("Расчёт для указанной в примере занятости.")
            lines.append(f"Свободно {gib} ГиБ ({number(available)} МиБ). Места для файла {enough}.")
        elif "квот" in text.lower():
            lines.append("Суммарную квоту хранилища проверяют отдельно.")
        return Conclusion(" ".join(lines), sources, "decimal_comparison")
    return None


def compare_size(question, docs, account):
    result = size_conclusion(question, docs, account)
    return result.text if result and result.method == "decimal_comparison" else None


def request_count(question, docs, account):
    """Складываем только явно дополнительные повторы за тот же интервал."""
    counts = re.search(
        r"(?<!\w)"
        + FIELD
        + r"\s+запрос\w*[^.!?\d]*?(?:\+|плюс|ещ[её]|дополнительно|\bи)\s+"
        + FIELD
        + r"\s+повтор\w*",
        question,
        re.IGNORECASE,
    )
    if not counts or not all(re.fullmatch(INTEGER, value) for value in counts.groups()):
        return None
    for doc in docs:
        text = doc["text"]
        rule = selected_rule(question, RATES.findall(text), account)
        retry = re.search(
            r"\bповтор\w*\s+(?:попытки|запросы)\s+(не\s+)?учитываются\b", text, re.IGNORECASE
        )
        if not rule or not retry:
            continue
        plan, limit, period = rule
        intervals = re.findall(
            r"\b(?:секунд[ау]?|минут[ау]?|час(?:а|ов)?|день|сутки)\b", question, re.IGNORECASE
        )
        if len(intervals) != 1:
            continue
        if not re.search(
            r"\b(?:за|в)\s+(?:(?:одну|один|1)\s+)?" + period + r"\b", question, re.IGNORECASE
        ):
            continue
        base, extra = (int("".join(n.split())) for n in counts.groups())
        total = base if retry[1] else base + extra
        difference = total - int(limit)
        verdict = f"Превышение - {difference}." if difference > 0 else "Превышения нет."
        return Conclusion(
            f"{retry[0]}. Всего учитывается {total}. Лимит {plan} - {limit} запросов в {period}. "
            + verdict,
            [doc],
            "request_count",
        )
    return None


TIME_UNIT = r"(день|дня|дней|сутки|суток|час|часа|часов)"
INTERVAL = r"(?<!\w)" + FIELD + r"\s+" + TIME_UNIT + r"\b"
TABLE_ROW = r"\b([a-z][\w-]*)\b\s*[\u2014\u2013:-]\s*"


def different_units(question, docs, account):
    """Сопоставляем счётчик и срок, даже если численные значения совпадают."""
    if not re.search(
        r"\b(?:сколько|сравн|дн|день|сут|срок|час|количе|разниц|отлич)", question, re.IGNORECASE
    ):
        return None
    counts, periods = [], []
    for doc in docs:
        for sentence in re.split(r"(?<=[.!?])\s+", doc["text"]):
            title, _, table = sentence.partition(":")
            if not safe_excerpt(title):
                continue
            rows = re.findall(
                TABLE_ROW + r"(\d+)(?:\s+" + TIME_UNIT + r")?(?=[.,;]|$)", table, re.IGNORECASE
            )
            rule = selected_rule(question, rows, account)
            if not rule:
                continue
            plan, limit, unit = rule
            if unit:
                periods.append((f"{title} ({plan}) - {limit} {unit}.", doc))
            elif re.match(r"(?:количество|число)\b", title, re.IGNORECASE):
                counts.append((f"{title} ({plan}) - {limit}.", doc))
    if len(counts) == len(periods) == 1:
        rows = counts + periods
        return Conclusion(
            "Показатели измеряются по-разному. " + " ".join(line for line, _ in rows),
            [doc for _, doc in rows],
            "different_units",
        )
    return None


def hours(amount, unit):
    return int("".join(amount.split())) * (1 if unit.lower().startswith("час") else 24)


def conditions(question, sentences, rule):
    """Оставляем оговорки к правилу и запрошенные дополнительные сведения."""
    focus = set(terms(question)) - set(terms(rule))
    for sentence in sentences:
        if sentence == rule or not safe_excerpt(sentence):
            continue
        if re.search(r"\b(?:на|для|тариф\w*)\s+[a-z][\w-]*\b", sentence, re.IGNORECASE):
            continue
        if focus.intersection(terms(sentence)) or re.search(
            r"обязател|требуется|нужен|только|досрочн|раньше срока", sentence, re.IGNORECASE
        ):
            yield sentence


def early_expiry(question, details):
    """Досрочное прекращение требует и правила, и указания на выполненное действие."""
    for sentence in details:
        effect = re.fullmatch(
            r"(.+?)\s+(?:исключает|удаляет|отменяет|прекращает) возможность "
            r"([\w -]+?) (?:раньше срока|досрочно)\.?",
            sentence,
            re.IGNORECASE,
        )
        if not effect or len(subject := terms(effect[1])) < 2:
            continue
        target = subject[-1]
        for statement in re.split(r"[;.!?]", question.lower()):
            clauses = re.split(r",|\b(?:и|но|а)\b", statement)
            for i, clause in enumerate(clauses):
                if re.search(r"\b(?:не|если|без|ли|возможно|могли)\b", clause):
                    continue
                completed = re.findall(r"\b[а-яё]+л(?:и|а|о)?\b", clause)
                if not set(subject[:-1]).intersection(terms(" ".join(completed))):
                    continue
                # У местоимения должен быть объект в предшествующей части этой же фразы.
                reference = (
                    i
                    and target in terms(clauses[i - 1])
                    and re.search(r"\b(?:его|е[её]|их)\s+[а-яё]+л(?:и|а|о)?\b", clause)
                )
                if target in terms(clause) or reference:
                    return f"Возможность {effect[2]} уже утрачена."
    return ""


def stated_periods(question):
    """Разделяем прошедшее время и срок выдачи по их контексту."""
    text = re.sub(
        r"\b(на|прошло|прош[её]л)\s+(?:(?:одни|один)\s+)?(сутки|час|день)\b",
        r"\1 1 \2",
        question.lower(),
    )
    periods = list(re.finditer(INTERVAL, text))
    elapsed = duration = None
    for period in periods:
        if not re.fullmatch(INTEGER, period[1]):
            return None, None
        before, after = text[: period.start()], text[period.end() :]
        if re.match(r"\s+назад\b", after) or re.search(
            r"\b(?:прошл[ои]|прош[её]л|минул[ои]|истекл[ои])(?:\s+уже)?\s*$", before
        ):
            if elapsed:
                return None, None
            elapsed = period.groups()
        elif not duration and (len(periods) == 1 or re.search(r"\bна\s*$", before)):
            duration = period.groups()
        else:
            return None, None
    return elapsed, duration


def period_verdict(limit, upper_bound, elapsed, duration):
    if not elapsed:
        relation = "превышает максимум" if hours(*duration) > limit else "укладывается в максимум"
        return f"Срок {relation} ({' '.join(duration)})."
    passed = hours(*elapsed)
    if upper_bound and not duration and passed <= limit:
        return (
            f"Прошло {' '.join(elapsed)}. По одному максимуму нельзя определить, истёк ли срок. "
            "Уточните длительность, указанную при выдаче."
        )
    actual = hours(*duration) if duration else limit
    if duration and (actual > limit or not upper_bound and actual != limit):
        return "Указанная длительность расходится с правилом. Уточните срок при выдаче."
    stated = f"Указанный срок - {' '.join(duration)}. " if duration else ""
    verdict = "Срок истёк" if passed >= actual else "Сам срок ещё не истёк"
    return f"{stated}{verdict} (прошло {' '.join(elapsed)})."


def duration_limit(question, docs, account):
    """Отличаем запрошенную длительность от уже прошедшего времени."""
    elapsed, duration = stated_periods(question)
    if not elapsed and not duration:
        return None
    for doc in docs:
        sentences = re.split(r"(?<=[.!?])\s+", doc["text"])
        for sentence in sentences:
            upper_bound = re.search(r"максимальн\w*\s+срок", sentence, re.IGNORECASE)
            if not upper_bound and not (
                elapsed and re.search(r"хранит|действует", sentence, re.IGNORECASE)
            ):
                continue
            rows = re.findall(
                r"\b(?:на|для)\s+(?:тариф\w*\s+)?([a-z][\w-]*)\b[^,;\u2014\u2013:]*[\u2014\u2013:-]\s*"
                + INTERVAL,
                sentence,
                re.IGNORECASE,
            ) or re.findall(TABLE_ROW + INTERVAL, sentence, re.IGNORECASE)
            header = "Максимальный срок" if upper_bound else "Срок"
            if rows:
                if not (rule := selected_rule(question, rows, account)):
                    continue
                plan, limit, unit = rule
                header += " для " + plan
            elif len(times := re.findall(INTERVAL, sentence, re.IGNORECASE)) == 1:
                if re.search(r"\b(?:для|на|тариф\w*)\s+[a-z][\w-]*\b", sentence, re.IGNORECASE):
                    continue
                limit, unit = times[0]
            else:
                continue
            if not re.fullmatch(INTEGER, limit):
                continue
            verdict = period_verdict(hours(limit, unit), upper_bound, elapsed, duration)
            details = list(conditions(question, sentences, sentence))
            line = f"{header} - {limit} {unit}. {verdict}"
            if elapsed and (effect := early_expiry(question, details)):
                line += " " + effect
            return Conclusion(" ".join([line, *details]), [doc], "duration_limit")
    return None


def operation_permissions(question, docs):
    """Сохраняем пары действие - роль, если в правиле явно разделены права."""
    if not re.search(r"смотр|чита|увидеть", question, re.IGNORECASE):
        return None
    for doc in docs:
        for sentence in re.split(r"(?<=[.!?])\s+", doc["text"]):
            pair = re.fullmatch(
                r"((?:Просмотр|Чтение) (?:доступен|доступно|разрешен|разрешено) [\w -]+)[,;]\s*"
                r"(восстановление|редактирование|изменение|удаление)\s*(?:[\u2014\u2013:-]|доступно|разрешено)\s*"
                r"([\w -]+)\.?",
                sentence,
                re.IGNORECASE,
            )
            if not pair or not safe_excerpt(sentence):
                continue
            action = pair[2].lower()
            stem = "восстанов|откат" if action == "восстановление" else action[:5]
            if re.search(stem, question, re.IGNORECASE):
                return Conclusion(
                    f"{pair[1]}. {action.capitalize()} доступно {pair[3]}.",
                    [doc],
                    "operation_permissions",
                )
    return None


def current_rate(question, docs, account):
    """При расхождении названного и фактического тарифа сравниваем по API."""
    current = account.get("plan")
    if not current or not RATE.search(question):
        return None
    for doc in docs:
        rates = RATES.findall(doc["text"])
        if not any(
            name != current and re.search(r"\b" + re.escape(name) + r"\b", question, re.IGNORECASE)
            for name, _, _ in rates
        ):
            continue
        for plan, limit, unit in rates:
            if plan == current:
                details = ""
                if "retry-after" in doc["text"].lower() and re.search(
                    r"\b429\b|retry[ -]?after", question, re.IGNORECASE
                ):
                    details = " " + " ".join(
                        s
                        for s in re.split(r"(?<=[.!?])\s+", doc["text"])
                        if safe_excerpt(s)
                        and re.search(r"retry-after|повторять запрос", s, re.IGNORECASE)
                    )
                return (
                    f"По данным учётной записи, ваш тариф - {current}. "
                    f"Лимит - {limit} запросов в {unit}.{details}"
                )
    return None


def supplement(question: str, docs: list[dict], tools: dict, answer: str) -> str:
    """Выводим недостающие детали из того же источника, без угадывания значений."""
    extra: list[str] = []
    for doc in docs:
        text = doc["text"]
        if RATE.search(question):
            current = tools.get("get_account", {}).get("plan")
            for plan, limit, unit in RATES.findall(text):
                named = re.search(r"\b" + re.escape(plan) + r"\b", question, re.IGNORECASE)
                if not (current == plan if current else named):
                    continue
                if not re.search(r"\b" + limit + r"\s+(?:запрос\w*\s+)?в\s+" + unit, answer):
                    extra.append(f"Лимит {plan} - {limit} запросов в {unit}.")
        if re.search("клиент|приложени|десктоп|установ", question, re.IGNORECASE) and not re.search(
            "веб|браузер|web", answer, re.IGNORECASE
        ):
            for sentence in re.split(r"(?<=[.!?])\s+", text):
                if "веб-интерфейс" in sentence.lower() and safe_excerpt(sentence):
                    extra.append(sentence)
    return "\n" + " ".join(dict.fromkeys(extra)) if extra else ""
