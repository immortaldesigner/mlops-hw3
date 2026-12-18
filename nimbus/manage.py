"""Запуск и остановка локальных служб. Не останавливаем чужие процессы."""

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime

import psutil
from dotenv import load_dotenv

from .bootstrap import setup

setup()
from . import config, storage
from .config import API, CFG, DOMAIN, HOME, LLM

load_dotenv(HOME / ".env")
storage.DB = config.DB = os.environ["DATABASE_URL"]
from scripts.models import command

from .stand import server, spawn, wait_ready


def run(*args):
    subprocess.run([sys.executable, *args], check=True)


def database():
    if os.name == "nt" and "@127.0.0.1:15432/" in config.DB:
        run("-m", "nimbus.bootstrap", "db")
    elif os.name != "nt" and "@127.0.0.1:15432/" in config.DB:
        subprocess.run(
            ["docker", "compose", "--env-file", str(HOME / ".env"), "up", "-d", "--wait", "db"],
            check=True,
        )


def process(name):
    path = HOME / (name + ".json")
    if path.exists():
        info = json.loads(path.read_text())
        try:
            proc = psutil.Process(info["pid"])
            if abs(proc.create_time() - info["started"]) < 0.001:
                return proc
        except psutil.NoSuchProcess:
            pass
    return None


def remember(name, child):
    (HOME / (name + ".json")).write_text(
        json.dumps({"pid": child.pid, "started": psutil.Process(child.pid).create_time()})
    )


def stop(name):
    proc = process(name)
    if proc:
        proc.terminate()
        proc.wait(timeout=15)


def launch(a):
    if not process("llm"):
        p = spawn("llm", command(CFG["model"], cpu=a.cpu), os.environ.copy())
        remember("llm", p)
        wait_ready(LLM, p, timeout=180)
    for name, url in [("domain", DOMAIN), ("api", API)]:
        if not process(name):
            remember(name, server(name, url, os.environ.copy()))
    health = wait_ready(API)
    if health["versions"] != config.versions():
        raise RuntimeError("Версия изменилась. Выполните down и up")
    print(json.dumps(health, ensure_ascii=False, indent=2))


def demo():
    import httpx

    from .client import headers, receive

    with httpx.Client(base_url=API, trust_env=False, timeout=60) as client:
        for i, q in enumerate(
            [
                "Разрешена ли загрузка файла 1100 МиБ по нашему тарифу?",
                "Есть ли сейчас массовый сбой загрузки?",
                "Для какой ОС я просил инструкции?",
                "Подготовь обращение о медленной загрузке файлов.",
            ]
        ):
            if i == 2:
                client.put(
                    "/memory/client_os",
                    headers=headers("alice"),
                    json={"value": "инструкции для Linux"},
                ).raise_for_status()
            print(q)
            r = receive(
                client, "alice", {"dialog": "demo" if i < 2 else "new", "text": q}, show=True
            )
        if "proposal" in r:
            print("Подтверждение и повтор учебного обращения")
            for _ in range(2):
                pid = r["proposal"]["id"]
                receive(
                    client,
                    "alice",
                    {"dialog": "new", "proposal_id": pid, "idempotency_key": pid},
                    show=True,
                )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("task")
    p.add_argument("--config", default=config.PROFILE)
    p.add_argument("--cpu", action="store_true")
    p.add_argument("--concurrency", type=int, default=1)
    p.add_argument("--out")
    a = p.parse_args()
    if a.task in {"setup", "env"}:
        run("tools/validate_data.py")
        return
    if a.task == "models":
        run("scripts/retrieval_models.py")
        command(CFG["model"], cpu=a.cpu)
        return
    if a.task == "down":
        for name in ("api", "domain", "llm"):
            stop(name)
        if os.name == "nt" and (HOME / "pgdata/PG_VERSION").exists():
            run("-m", "nimbus.bootstrap", "stop")
        elif os.name != "nt" and "@127.0.0.1:15432/" in config.DB:
            subprocess.run(
                ["docker", "compose", "--env-file", str(HOME / ".env"), "stop", "db"], check=True
            )
        return
    if a.task == "health":
        print(json.dumps(wait_ready(API, timeout=8), ensure_ascii=False, indent=2))
        return
    if a.task == "demo":
        demo()
        return
    database()
    if a.task == "test":
        os.environ.update(
            HYPOTHESIS_STORAGE_DIRECTORY=str(HOME / "hyp"), COVERAGE_FILE=str(HOME / ".coverage")
        )
        run("tools/validate_data.py")
        run(
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "--cov=nimbus",
            "--cov-report=term-missing",
        )
    elif a.task in {"up", "seed"}:
        if a.task == "up":
            run("scripts/retrieval_models.py")
        print(storage.initialize())
        if a.task == "up":
            launch(a)
    elif a.task in {"dev", "eval", "load"}:
        dest = a.out or str(
            HOME / "runs" / f"{a.task}-{config.PROFILE}-{datetime.now():%Y%m%d-%H%M%S}"
        )
        print("Результаты", dest, flush=True)
        run("-m", "nimbus.evaluate", a.task, "--out", dest, "--concurrency", str(a.concurrency))


if __name__ == "__main__":
    main()
