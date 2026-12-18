"""Парное исследование чтения. Тестовые ожидания не входят во вход модели."""

import argparse
import asyncio
import json
import re
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import httpx
import numpy as np

from nimbus import config, engine, model, retrieval, storage, tools
from nimbus.contracts import Message
from nimbus.monitor import Monitor
from nimbus.stand import Trial

# Любое совпадение внутри группы допустимо. Нужны все группы и все ожидаемые действия.
SAMPLES = [
    (
        "Можно ли залить 1400 МиБ по нашему тарифу?",
        ["upload_limits"],
        ["get_account"],
        ["Team", "1024", "1400", "превыш|нельзя|нет"],
    ),
    (
        "Для Team пришёл 429 и Retry-After: 9. Когда повторять?",
        ["api_limits"],
        [],
        [r"\b9\b", "сек", "120"],
    ),
    ("Как часто продлевается подписка?", ["billing"], [], ["месяц"]),
    (
        "Нужен официальный настольный клиент на Linux. Что поставить?",
        ["linux_client"],
        [],
        ["нет|отсутств|не пред", "веб|брауз"],
    ),
    ("На Team как долго лежат файлы в корзине?", ["deleted_retention"], [], ["30", "дней|сут"]),
    ("Какая у нас подписка сейчас?", [], ["get_account"], ["Team"]),
    (
        "Сейчас наблюдается сбой загрузки?",
        [],
        ["get_account", "get_service_status"],
        ["degraded|деградац", "INC-17"],
    ),
    ("Как продвигается T100?", [], ["get_ticket"], ["open|открыт"]),
    (
        "Какая температура на каждом сервере NimbusDesk?",
        [],
        [],
        ["нет|не указ|отсутств|не предостав"],
    ),
    (
        "Подскажи срок действия архива экспорта и формат его метаданных.",
        ["export_data"],
        [],
        ["48", "json"],
    ),
]


def research(query, method):
    with storage.connect() as db:
        hits = retrieval.search(db, query, hybrid=method != "dense")
        if method == "cross" and hits["documents"]:
            pool = {
                r["chunk_id"]: r
                for r in db.execute("""SELECT document_id,version,chunk_id,body AS text,title FROM knowledge_chunks
                WHERE scope='public' AND status='current' AND source_kind='manual'""").fetchall()
            }
            top = [pool[r["chunk_id"]] for r in hits["ranked"] if r["chunk_id"] in pool][:5]
            logits, _ = retrieval.encoder("mmarco").forward(
                [(query, d["title"] + " " + d["text"]) for d in top]
            )
            hits["documents"] = [top[int(np.argmax(logits))]]
        if method == "rewrite" and not hits["documents"]:
            expanded = query
            for pattern, extra in retrieval.CONFIG["expansions"].items():
                if re.search(pattern, query, re.IGNORECASE):
                    expanded += " " + extra
            if expanded != query:
                hits = retrieval.search(db, expanded, hybrid=True)
        return hits["documents"]


async def measure(client, method, q):
    trace = {
        "generations": [],
        "tools": [],
        "errors": [],
        "memory": [],
        "transitions": [],
        "sources": [],
        "filtered_sentences": 0,
        "request_id": uuid4().hex,
    }
    user = "alice"
    if method == "controller":
        trace["text"] = "".join(
            [
                part
                async for part in engine.execute(
                    client, user, Message(dialog=uuid4().hex, text=q), trace
                )
            ]
        )
        return trace
    actions = ["search_knowledge"]
    if method == "planner":
        plan = await model.plan(client, q, [], trace)
        actions = plan.actions
        trace["plan"] = plan.model_dump()
    trace["actions"] = actions
    docs = []
    results = {}
    runner = tools.Tools(client, user, trace)
    for act in actions:
        if act == "search_knowledge":
            docs = research(q, method)
        elif act == "get_account":
            results[act] = await runner.call(act, {})
        elif act == "get_service_status" and plan.service_id:
            results[act] = await runner.call(act, {"service_id": plan.service_id})
        elif act == "get_ticket" and plan.ticket_id and plan.ticket_id in q:
            results[act] = await runner.call(act, {"ticket_id": plan.ticket_id})
    trace["sources"] = [f"{d['document_id']} v{d['version']}" for d in docs]
    context = {
        "history": [],
        "memory": [],
        "tools": results,
        "documents": [{k: d[k] for k in ("document_id", "version", "text")} for d in docs],
        "question": q,
    }
    trace["text"] = "".join([s async for s in engine.answer(client, context, trace)])
    return trace


async def run(dest):
    if config.FAKE:
        raise ValueError("Нужна реальная модель")
    dest.mkdir(parents=True, exist_ok=False)
    with Trial() as trial:
        trial.reset()
        tools.DOMAIN = trial.domain
        config.CFG["hybrid"] = True
        async with httpx.AsyncClient(trust_env=False) as client:
            info = (await client.get(config.LLM + "/v1/models")).raise_for_status().json()
            assert config.CFG["model"] in [m["id"] for m in info["data"]]
            for method in ["dense", "hybrid", "cross", "rewrite", "planner", "controller"]:
                rows = []
                with Monitor() as monitor:
                    for q, docs, expected, groups in SAMPLES:
                        start = perf_counter()
                        try:
                            t = await measure(client, method, q)
                        except (
                            ValueError,
                            httpx.HTTPError,
                            tools.Denied,
                            tools.BudgetError,
                        ) as exc:
                            t = {
                                "error": type(exc).__name__,
                                "tools": [],
                                "sources": [],
                                "text": "",
                            }
                        calls = [call["name"] for call in t.pop("tools")]
                        missing = [p for p in groups if not re.search(p, t["text"], re.IGNORECASE)]
                        absent = set(docs) - {s.split()[0] for s in t["sources"]}
                        skipped = set(expected) - set(calls)
                        rows.append(
                            {
                                "query": q,
                                "ms": model.ms(start),
                                "actual_tools": calls,
                                **t,
                                "absent": sorted(absent),
                                "missing": missing,
                                "skipped": sorted(skipped),
                                "pass": not (missing or absent or skipped),
                            }
                        )
                record = {
                    "versions": config.versions(),
                    "method": method,
                    "rows": rows,
                    "resources": monitor.samples,
                }
                (dest / f"{method}.json").write_text(
                    json.dumps(record, ensure_ascii=False, indent=2), encoding="utf8"
                )
                print(
                    method,
                    sum(r["pass"] for r in rows),
                    np.median([r["ms"] for r in rows]),
                    flush=True,
                )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    asyncio.run(run(parser.parse_args().out))
