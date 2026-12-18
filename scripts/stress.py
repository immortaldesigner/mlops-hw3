"""Расширенная серия, независимая от официальных 10 запросов на уровень."""

import argparse
import re
import statistics
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import perf_counter

import numpy as np

from nimbus import config
from nimbus.client import InterruptedStream, headers, receive
from nimbus.evaluate import save
from nimbus.monitor import Monitor
from nimbus.stand import Trial, wait_ready

EXPECTED = [
    r"\b30\b",
    "Team",
    "INC-17",
    "Business|нет|только|не доступ|недоступ",
    "нет|отсутств|не указ|не доступ|неизвест",
    r"\b7\b",
    "веб|браузер",
    "open",
    r"\b48\b",
    r"\b120\b",
]


def series(trial, folder, c, repeats):
    trial.reset()
    questions = config.read("conf/evaluation.json")["load"]

    def ask(i):
        j = i % len(questions)
        t = perf_counter()
        try:
            r = receive(trial.http, "alice", {"dialog": f"s{i}", "text": questions[j]})
        except InterruptedStream as exc:
            r = exc.result
        except Exception as exc:  # noqa: BLE001
            r = {
                "state": "error",
                "error": type(exc).__name__,
                "ttft_ms": None,
                "duration_ms": 1000 * (perf_counter() - t),
                "text": "",
            }
        r.update(start=t, index=j, match=bool(re.search(EXPECTED[j], r["text"], re.IGNORECASE)))
        return r

    with ThreadPoolExecutor(c) as pool:
        warm = list(pool.map(ask, range(-c, 0)))
        with Monitor() as monitor:
            t = perf_counter()
            rows = list(pool.map(ask, range(len(questions) * repeats)))
            elapsed = perf_counter() - t
    for row in rows:
        if row.get("request_id") and row["state"] != "error":
            tr = (
                trial.http.get("/requests/" + row["request_id"], headers=headers("alice"))
                .raise_for_status()
                .json()["trace"]
            )
            row.update(
                queue=tr.get("queue"),
                queue_ms=tr.get("queue_ms"),
                tokens=sum(g.get("output_tokens") or 0 for g in tr["generations"]),
            )
    n = len(rows)
    stats = {
        "concurrency": c,
        "n": n,
        "seconds": elapsed,
        "rps": n / elapsed,
        "success": sum(r["state"] == "completed" and r["ttft_ms"] is not None for r in rows),
        "markers": sum(r["match"] and r["state"] == "completed" for r in rows),
    }
    for key in ["ttft_ms", "duration_ms", "queue_ms"]:
        values = [r[key] for r in rows if r.get(key) is not None]
        if values:
            stats[key] = [statistics.median(values), float(np.percentile(values, 95))]
    save(
        folder / f"{c}.json",
        {"summary": stats, "samples": monitor.samples, "warm": warm, "requests": rows},
    )
    print(stats, flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--levels", type=int, nargs="+", default=[2, 4, 8, 12])
    p.add_argument("--repeats", type=int, default=3)
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    wait_ready(config.LLM, timeout=8)
    with Trial() as trial:
        served = (
            trial.http.get(config.LLM + "/v1/models").raise_for_status().json()["data"][0]["id"]
        )
        if served != config.CFG["model"]:
            raise ValueError("Активная модель не совпадает с конфигурацией")
        save(
            args.out / "setup.json",
            {
                "versions": config.versions(),
                "questions": config.read("conf/evaluation.json")["load"],
                "patterns": EXPECTED,
            },
        )
        for level in args.levels:
            series(trial, args.out, level, args.repeats)
