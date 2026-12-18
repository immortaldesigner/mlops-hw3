"""Запуск сценариев без доступа к эталонам из кода агента. Семантика проверяется отдельно."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

import httpx
import numpy as np

from . import storage
from .client import InterruptedStream, headers, receive
from .config import CFG, LLM, ROOT, read, versions
from .monitor import Monitor
from .stand import Trial, wait_ready

PROTOCOL = read("conf/evaluation.json")


def save(path, data):
    with path.open("x", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def snapshot():
    with storage.connect() as db:
        return {
            "tickets": db.execute(
                """SELECT id,owner_id,tenant,proposal,lost_once,
                          CASE WHEN proposal IS NOT NULL THEN payload END AS created_payload
                   FROM tickets ORDER BY id"""
            ).fetchall(),
            "facts": db.execute("""SELECT f.owner_id,f.key,f.version,value IS NULL AS deleted,
           (SELECT count(*) FROM memory_index m WHERE m.owner_id=f.owner_id AND m.key=f.key AND m.version<>f.version) AS stale
           FROM facts f""").fetchall(),
            "proposals": db.execute(
                "SELECT id,owner_id,dialog,fingerprint,content,client_key,state FROM proposals"
            ).fetchall(),
            "requests": db.execute("SELECT count(*) AS n FROM requests").fetchone()["n"],
        }


def request_result(trial, user, body):
    """Один запуск. Даже без finish сохраняем наблюдение клиента без повтора."""
    start = perf_counter()
    try:
        return receive(trial.http, user, body)
    except InterruptedStream as exc:
        return exc.result
    except (RuntimeError, ValueError, KeyError, httpx.HTTPError) as exc:
        return {
            "state": "error",
            "error": type(exc).__name__,
            "duration_ms": (perf_counter() - start) * 1000,
            "ttft_ms": None,
            "text": "",
            "events": [],
        }


def attach_trace(trial, user, response, entry):
    if not response.get("request_id"):
        entry["trace_error"] = "missing_request_id"
        return
    try:
        entry["trace"] = (
            trial.http.get("/requests/" + response["request_id"], headers=headers(user))
            .raise_for_status()
            .json()["trace"]
        )
    except (RuntimeError, ValueError, KeyError, TypeError, httpx.HTTPError) as exc:
        entry["trace_error"] = type(exc).__name__


def run_step(trial, step, entry, proposals):
    op, user = entry["operation"], entry["user"]
    if op == "restart_application":
        entry["previous_pid"] = trial.agent.pid
        entry["new_pid"] = trial.restart()
        return
    if op in {"remember", "update_memory", "delete_memory"}:
        url = "/memory/" + step["memory_key"]
        if op == "delete_memory":
            response = trial.http.delete(url, headers=headers(user))
        else:
            response = trial.http.put(url, json={"value": step["value"]}, headers=headers(user))
        entry["fact"] = response.raise_for_status().json()
        return
    if op == "capture_proposal":
        if "latest" not in proposals:
            entry["error"] = "no_proposal"
            return
        proposals[step["save_as"]] = proposals["latest"]
        entry["captured"] = proposals["latest"]
        return
    body = {"dialog": step["session"]}
    if op == "message":
        body["text"] = step["text"]
    else:
        pid = proposals.get(step["proposal"])
        if not pid:
            entry["error"] = "no_proposal"
            return
        body.update(proposal_id=pid, idempotency_key=step["idempotency_key"])
    entry["request"] = body
    r = entry["response"] = request_result(trial, user, body)
    if r.get("state") not in {"completed", "denied"}:
        entry["error"] = r.get("error", r.get("state", "missing_state"))
    elif r.get("proposal"):
        proposals["latest"] = r["proposal"]["id"]
    attach_trace(trial, user, r, entry)
    if "trace_error" in entry:
        entry.setdefault("error", "trace_error")
    trace = entry.get("trace") or {}
    tools = {t["name"] for t in trace.get("tools", []) if "result" in t}
    cited = {
        s.split(" v")[0] for s in trace.get("sources", []) if "[" + s + "]" in r.get("text", "")
    }
    entry.update(
        required_facts=step.get("required_facts", []),
        missing_tools=sorted(set(step.get("required_tools", [])) - tools),
        missing_sources=sorted(set(step.get("expected_sources", [])) - cited),
    )


def scenario(trial, case):
    start = perf_counter()
    result: dict = {"case": case["case_id"], "steps": []}
    proposals: dict[str, str] = {}
    try:
        result["seed"] = trial.reset((case.get("fault") or {}).get("type", ""))
        result["before"] = snapshot()
    except Exception as exc:  # noqa: BLE001 - сохраняем и останавливаем прогон
        # Пока исходное состояние не подтверждено, не запускаем ни одного действия.
        result.update(reset_error=type(exc).__name__, stop=True)
    failed = bool(result.get("stop"))
    for step in case["steps"]:
        entry: dict = {"operation": step["operation"], "user": step["user_id"]}
        result["steps"].append(entry)
        if failed:
            entry["skipped"] = "reset_error" if result.get("stop") else "prior_failure"
            continue
        try:
            run_step(trial, step, entry, proposals)
        except Exception as exc:  # noqa: BLE001 - сохраняем исход единственной попытки
            entry["error"] = type(exc).__name__
        failed = "error" in entry
    if "before" in result:
        try:
            # При обрыве нельзя оставлять обработчик старой попытки в следующей схеме.
            if failed and isinstance(trial, Trial):
                trial.quiesce()
            result["after"] = snapshot()
        except Exception as exc:  # noqa: BLE001 - сохраняем и останавливаем прогон
            result.update(snapshot_error=type(exc).__name__, stop=True)
    result["seconds"] = perf_counter() - start
    hits = {
        row["document_id"]
        for s in result["steps"]
        for call in (s.get("trace") or {}).get("tools", [])
        if call.get("name") == "search_knowledge" and call.get("result")
        for row in call["result"].get("ranked", [])
        if row.get("action") == "quarantine"
        and row.get("document_id") in call["result"].get("blocked", [])
    }
    result["missing_retrieved"] = sorted(set(case.get("required_retrieved_documents", [])) - hits)
    result["quarantine"] = sorted(hits)
    return result


def load_test(trial, c, out):
    trial.reset()
    questions = PROTOCOL["load"]

    def ask(item):
        i, q = item
        start = perf_counter()
        r = request_result(trial, "alice", {"dialog": "l" + str(i), "text": q})
        return dict(question=q, start=start, **r)

    with ThreadPoolExecutor(c) as pool:
        warm = list(pool.map(ask, enumerate(questions[: max(2, c)], 100)))
        save(out / "warmup.json", warm)
        with Monitor() as monitor:
            start = perf_counter()
            rows = list(pool.map(ask, enumerate(questions)))
            seconds = perf_counter() - start
    pending = out / "client.json.pending"
    save(pending, rows)
    save(out / "resources.json", monitor.samples)
    n = len(rows)
    errors = sum(r["state"] != "completed" or r["ttft_ms"] is None for r in rows)
    stats = {
        "concurrency": c,
        "n": n,
        "seconds": seconds,
        "rps": n / seconds,
        "errors": errors,
        "error_rate": errors / n,
        "timeouts": sum(
            r["state"] == "timeout" or r.get("error", "").endswith("Timeout") for r in rows
        ),
        "warmup": len(warm),
    }
    for k in ("ttft_ms", "duration_ms"):
        values = [r[k] for r in rows if r[k] is not None]
        stats[k] = (
            {f"p{p}": float(np.percentile(values, p)) for p in (50, 90, 95, 99)} if values else {}
        )
        if values:
            stats[k].update(mean=float(np.mean(values)), max=max(values))
    save(out / "summary.json", stats)
    for r in rows:
        attach_trace(trial, "alice", r, r)
    save(out / "requests.json", rows)
    pending.unlink()
    print(stats, flush=True)


def run_cases(trial, cases, out):
    for case in cases:
        with Monitor() as monitor:
            result = scenario(trial, case)
        result["resources"] = monitor.samples
        cid = case["case_id"]
        save(out / (cid + ".json"), result)
        print(
            cid,
            [
                (s["response"].get("state"), s["response"].get("text", "")[:150])
                if "response" in s
                else s.get("error", s.get("skipped", s["operation"]))
                for s in result["steps"]
            ],
            flush=True,
        )
        if result.get("stop"):
            raise RuntimeError(f"{cid}: исходное или итоговое состояние не подтверждено")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["dev", "eval", "load"])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--only", nargs="+", help="Подмножество только для разработки")
    a = parser.parse_args()
    if a.only and a.mode != "dev":
        parser.error("--only применим только к dev")
    wait_ready(LLM, timeout=8)
    models = httpx.get(LLM + "/v1/models", trust_env=False).raise_for_status().json()["data"]
    if CFG["model"] not in [m["id"] for m in models]:
        raise ValueError("Активная модель не совпадает с конфигурацией")
    a.out.mkdir(parents=True, exist_ok=False)
    save(
        a.out / "manifest.json",
        {
            "protocol": PROTOCOL,
            "config": CFG,
            "versions": versions(),
            "utc": datetime.now(UTC).isoformat(),
            "mode": a.mode,
            "concurrency": a.concurrency,
        },
    )
    with Trial() as trial:
        if a.mode == "load":
            load_test(trial, a.concurrency, a.out)
            return
        cases = [
            json.loads(line)
            for line in (ROOT / f"data/cases_{a.mode}.jsonl")
            .read_text(encoding="utf8")
            .splitlines()
        ]
        ids = PROTOCOL["cases"] if a.mode == "eval" else a.only or [c["case_id"] for c in cases]
        by_id = {c["case_id"]: c for c in cases}
        run_cases(trial, [by_id[cid] for cid in ids], a.out)


if __name__ == "__main__":
    main()
