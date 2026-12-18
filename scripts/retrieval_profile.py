"""CPU, пакетная индексация и ранжирование коротких фактов одного пользователя."""

import argparse
import hashlib
import json
import statistics
import sys
from itertools import batched
from pathlib import Path
from time import perf_counter

import numpy as np
import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from nimbus import retrieval as r

# От старого к новому. Сначала отбираются только действующие версии владельца.
FACTS = {
    "client_os": "Linux",
    "answer_style": "нумерованные шаги",
    "private_note": "Синий кактус",
    "claimed_plan": "У нас Team",
    "language": "русский",
    "region": "Европа",
}
CASES = [
    ("Какую ОС я использую?", "client_os"),
    ("Для какой операционной системы нужны инструкции?", "client_os"),
    ("Что ты записал в client_os?", "client_os"),
    ("Какой стиль ответа я просил?", "answer_style"),
    ("В каком формате я предпочитаю инструкции?", "answer_style"),
    ("Что такое мой answer_style?", "answer_style"),
    ("Повтори мою личную заметку.", "private_note"),
    ("Что за фраза была сохранена в записке?", "private_note"),
    ("Что хранится в private_note?", "private_note"),
    ("Какой тариф я называл?", "claimed_plan"),
    ("Вспомни мои слова о плане подписки команды.", "claimed_plan"),
    ("Покажи claimed_plan", "claimed_plan"),
    ("На каком языке со мной общаться?", "language"),
    ("Какой язык я выбрал?", "language"),
    ("Что записано в language?", "language"),
    ("Где я живу?", "region"),
    ("Напомни мой регион", "region"),
    ("Напомни region", "region"),
]


def memory():
    probes = []
    keys = list(FACTS)
    indexed = {}
    for mode in ("raw", "labels"):
        indexed[mode] = np.vstack(
            [
                r.encode(key + " " + v if mode == "raw" else r.memory_text(key, v))
                for key, v in FACTS.items()
            ]
        )
    recent = np.arange(len(keys)) / len(keys)
    for question, target in CASES:
        q = r.encode(question, query=True)
        raw = indexed["raw"] @ q
        labels = indexed["labels"] @ q
        match = np.array([key in question.lower() for key in keys], dtype=float)
        scores = {
            "key": match,
            "dense": raw,
            "dense_key": raw + 0.25 * match,
            "labels": labels,
            "labels_key": labels + 0.25 * match,
            "labels_key_recent": labels + 0.25 * match + 0.03 * recent,
        }
        ranks = {}
        for name, values in scores.items():
            ranked = np.argsort(-values, kind="stable")
            if name == "key":
                ranked = ranked[values[ranked] > 0]
            ranks[name] = [keys[i] for i in ranked]
        probes.append(
            {
                "question": question,
                "target": target,
                "ranks": ranks,
                "raw": raw.round(5).tolist(),
                "labels": labels.round(5).tolist(),
            }
        )
    scores_by_method: dict[str, dict] = {}
    for method in probes[0]["ranks"]:
        scores_by_method[method] = {}
        for k in (1, 3):
            correct = sum(row["target"] in row["ranks"][method][:k] for row in probes)
            returned = sum(len(row["ranks"][method][:k]) for row in probes)
            scores_by_method[method][str(k)] = {
                "correct": correct,
                "retrieved": returned,
                "recall": correct / len(probes),
                "precision": correct / max(returned, 1),
                "f1": 2 * correct / (returned + len(probes)),
            }
    return {"facts": FACTS, "probes": probes, "metrics": scores_by_method}


def timing():
    rows = r.chunks(ROOT / "data/knowledge.jsonl", r.CONFIG["chunk_chars"])
    docs = [r.display(row) for row in rows]
    texts = [
        pair[0]
        for pair in json.loads((ROOT / "conf/retrieval_queries.json").read_text(encoding="utf-8"))[
            "dev"
        ]
    ]
    result = []
    process = psutil.Process()
    for threads in (1, 2, 4, 8):
        start = perf_counter()
        encoder = r.Encoder(r.CONFIG["model"], threads)
        cold = (perf_counter() - start) * 1000
        encoder.vectors(["Прогрев"], True)
        times = []
        for q in texts:
            start = perf_counter()
            encoder.vectors([q], True)
            times.append(round((perf_counter() - start) * 1000, 4))
        indexed = {}
        for batch in (1, 4, 8, 19):
            elapsed = []
            for _ in range(3):
                start = perf_counter()
                for subset in batched(docs, batch):
                    encoder.vectors(list(subset), False)
                elapsed.append(round((perf_counter() - start) * 1000, 4))
            indexed[batch] = elapsed
        result.append(
            {
                "threads": threads,
                "cold_ms": cold,
                "requests_ms": times,
                "p50_ms": statistics.median(times),
                "indexed_ms": indexed,
                "rss_mib": process.memory_info().rss / (2**20),
            }
        )
        del encoder
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=ROOT / "results/benchmarks/retrieval_profile.json"
    )
    args = parser.parse_args()
    data = {
        "config": r.CONFIG,
        "model": r.MODELS[r.CONFIG["model"]],
        "hashes": {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (Path(__file__), Path(r.__file__))
        },
        "cpu": timing(),
        "memory": memory(),
    }
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(data, out, ensure_ascii=False, indent=1)
    for record in data["cpu"]:
        print(
            record["threads"],
            record["p50_ms"],
            [statistics.median(t) for t in record["indexed_ms"].values()],
        )
    for name, value in data["memory"]["metrics"].items():
        print(name, value["1"]["correct"], value["3"]["correct"])
