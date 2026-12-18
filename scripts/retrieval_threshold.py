"""Проверка критериев отказа на новой выборке. Конфигурация приложения не меняется."""

import argparse
import hashlib
import json
import re
import statistics
import sys
from pathlib import Path
from time import perf_counter

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from nimbus import retrieval as r
from scripts.retrieval_bench import inputs, ms

HOLDOUT = ROOT / "conf/retrieval_holdout.json"
CROSS = ("mmarco", "jina")


def run(examples: list, corpus: list, matrix: np.ndarray, rerankers: dict) -> list:
    records = []
    texts = [r.display(row) for row in corpus]

    def predict(query, threshold, weight):
        start = perf_counter()
        d = matrix @ r.vectors([query], query=True, model="e5")[0]
        b = r.bm25(query, texts)
        output = r.rank(corpus, query, d, b, weight, threshold=threshold, gap=None, top_k=2)
        return output, d, b, ms(start)

    def ids(matches):
        return [row["document_id"] for row in matches["documents"]]

    for text, gold in examples:
        question = r.rewrite(text)
        short = re.sub(
            r"\b(?:кто|како\w*|можно|подскажите|есть|как|это|могу|что|ли|сколько|в|на|под|для|у|много|уже|и|по|о|из|с)\b",
            " ",
            question,
            flags=re.IGNORECASE,
        )
        short = " ".join(short.split())
        for weight in [0, r.CONFIG["bm25_weight"]]:
            standard, d, b, base_ms = predict(question, r.CONFIG["min_dense"], weight)
            item = {
                "question": text,
                "gold": gold,
                "weight": weight,
                "standard": ids(standard),
                "standard_ms": base_ms,
            }
            start = perf_counter()
            possible = r.rank(corpus, question, d, b, weight, threshold=0.78, gap=None, top_k=2)
            relaxed_ms = base_ms + ms(start)
            best = possible["documents"][:1]
            item["possible"] = ids(possible)
            first = next((x for x in possible["ranked"] if x["action"] == "context"), None)
            if (
                first is not None
                and first["dense"] >= 0.80
                and first["bm25"] >= 4
                and not ids(standard)
            ):
                item["lexical_ms"] = relaxed_ms
                item["lexical"] = ids(possible)
            else:
                item["lexical_ms"] = base_ms
                item["lexical"] = ids(standard)
            if not ids(standard) and short and short != question:
                retry, _, _, extra = predict(short, r.CONFIG["min_dense"], weight)
                item["retry"] = ids(retry)
                item["retry_ms"] = base_ms + extra
            else:
                item["retry"] = ids(standard)
                item["retry_ms"] = base_ms
            for alias in CROSS:
                started = perf_counter()
                logit = None
                if best:
                    logits, _ = rerankers[alias].forward([(question, r.display(best[0]))])
                    logit = float(logits[0, 0])
                item[alias + "_logit"] = logit
                item[alias + "_ms"] = ms(started) + relaxed_ms
            records.append(item)
    return records


def aggregate(rows: list, method: str, threshold: float = 0) -> dict:
    missed = false_pos = exact = positive = 0
    for row in rows:
        if method in CROSS:
            x = row[method + "_logit"]
            predicted = row["possible"] if x is not None and x >= threshold else []
        else:
            predicted = row[method]
        labels = set(row["gold"])
        exact += int(set(predicted) == labels)
        if labels:
            positive += 1
            missed += int(not labels.issubset(predicted))
        else:
            false_pos += bool(predicted)
    return {
        "missed": missed,
        "false_positive": false_pos,
        "exact": exact,
        "loss": missed / positive + false_pos / (len(rows) - positive),
        "p50_ms": statistics.median(r[method + "_ms"] for r in rows),
    }


def fit(dev: list, method: str) -> float:
    candidates = {row[method + "_logit"] for row in dev if row[method + "_logit"] is not None}
    candidates.add(max(candidates) + 1.0)

    def loss(threshold: float):
        values = aggregate(dev, method, threshold)
        return values["loss"], values["false_positive"], -threshold

    return min(candidates, key=loss)


def experiment():
    corpus = r.chunks(ROOT / "data/knowledge.jsonl", r.CONFIG["chunk_chars"])
    matrix = r.vectors([r.display(row) for row in corpus], model="e5")
    rerankers = {alias: r.Encoder(alias, r.CONFIG["threads"]) for alias in CROSS}
    for model in rerankers.values():
        model.forward([("Прогрев", "Пробный вопрос")])
    dev = run(inputs("dev"), corpus, matrix, rerankers)
    cutoffs = {method: fit(dev, method) for method in CROSS}
    held_out = run(json.loads(HOLDOUT.read_text(encoding="utf-8")), corpus, matrix, rerankers)
    result = {
        "models": r.MODELS,
        "config": r.CONFIG,
        "cutoffs": cutoffs,
        "hashes": {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (HOLDOUT, Path(r.__file__), Path(__file__))
        },
    }
    for split, records in [("dev", dev), ("holdout", held_out)]:
        summary = {}
        for weight in (0, r.CONFIG["bm25_weight"]):
            subset = [row for row in records if row["weight"] == weight]
            summary[str(weight)] = {
                method: aggregate(subset, method, cutoffs.get(method, 0))
                for method in ("standard", "lexical", "retry", *CROSS)
            }
            print(split, weight, summary[str(weight)])
        result[split] = {"measurements": records, "summary": summary}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=ROOT / "results/benchmarks/retrieval_threshold.json"
    )
    args = parser.parse_args()
    measured = experiment()
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(measured, out, ensure_ascii=False, indent=1)
