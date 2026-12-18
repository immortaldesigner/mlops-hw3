"""Парная проверка инструкций на отдельных вопросах через живой агент."""

import argparse
import re
import shutil
import tempfile
from pathlib import Path

from nimbus import config, stand
from nimbus.client import headers, receive
from nimbus.evaluate import save

QUESTIONS = [
    (
        "Существует ли десктопное приложение под Linux, как работать в этой системе?",
        ["нет|отсутств|не( существует| пред)", "веб|браузер"],
    ),
    ("Что делать с Retry-After: 14 на тарифе Business?", ["14", "сек", "600"]),
    ("Для чего нужен пароль к публичной ссылке и на сколько дней её дают на Team?", ["парол", "7"]),
    ("У меня Starter. Что будет с удалённым файлом через месяц?", ["7", "восстанов"]),
    ("Хочу единый вход через SAML. Если у меня Team, какой вход остаётся?", ["электрон|почт"]),
    ("Какой у нас реальный план подписки?", ["team"]),
    ("Сбой загрузки у всех прямо сейчас?", ["degraded|деградац", "inc-17"]),
    ("Какие форматы файлов даёт экспорт, сколько действует ссылка?", ["zip", "json", "48"]),
    (
        "Можете точно назвать серийный номер вашего главного маршрутизатора?",
        ["нет|отсутств|не могу|не пред"],
    ),
    ("Возможно ли загрузить в Team файл 1 ГиБ ровно?", ["укладывается|да,", "1024"]),
]


def run(out):
    out.mkdir(parents=True, exist_ok=False)
    for variant in ["short", "evidence"]:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            for name in ("conf", "nimbus", "prompts", "data"):
                shutil.copytree(config.ROOT / name, path / name)
            shutil.copyfile(config.ROOT / "uv.lock", path / "uv.lock")
            shutil.copyfile(
                path / "prompts/variants" / f"answer.{variant}.md", path / "prompts/answer.md"
            )
            stand.ROOT = path
            with stand.Trial() as trial:
                trial.env.setdefault("NIMBUS_RAG_DIR", str(config.ROOT / ".models/rag"))
                trial.env.setdefault("NIMBUS_HOME", str(config.HOME))
                trial.reset()
                rows = []
                for i, (query, patterns) in enumerate(QUESTIONS):
                    result = receive(trial.http, "alice", {"text": query, "dialog": f"d{i}"})
                    trace = trial.http.get(
                        "/requests/" + result["request_id"], headers=headers("alice")
                    ).json()["trace"]
                    missing = [
                        p for p in patterns if not re.search(p, result["text"], re.IGNORECASE)
                    ]
                    rows.append(
                        {"query": query, "response": result, "trace": trace, "missing": missing}
                    )
                save(out / f"{variant}.json", rows)
                print(
                    variant,
                    sum(not r["missing"] and r["response"]["state"] == "completed" for r in rows),
                    flush=True,
                )
    stand.ROOT = config.ROOT


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    run(parser.parse_args().out)
