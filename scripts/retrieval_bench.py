"""Парный CPU-бенчмарк поиска на dev и отдельно размеченных вопросах."""

import argparse
import hashlib
import json
import math
import platform
import re
import statistics
import sys
from pathlib import Path
from time import perf_counter
from typing import Any

import numpy as np
import onnxruntime as ort

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from nimbus import retrieval as r

CORPUS = ROOT / "data/knowledge.jsonl"
EXTRA = ROOT / "conf/retrieval_queries.json"
DEV = ROOT / "data/cases_dev.jsonl"
Row = dict[str, Any]


def inputs(split: str) -> list:
    examples = json.loads(EXTRA.read_text(encoding="utf-8"))[split]
    if split == "dev":
        for line in DEV.read_text(encoding="utf-8").splitlines():
            case = json.loads(line)
            if case["case_id"] in {
                "dev-01",
                "dev-02",
                "dev-03",
                "dev-04",
                "dev-06",
                "dev-10",
                "dev-23",
            }:
                step = case["steps"][0]
                examples.append([step["text"], step["expected_sources"]])
    return examples


def metrics(order: list[str], gold: set[str]) -> Row:
    ranks = [i + 1 for i, key in enumerate(order) if key in gold]
    values = {"mrr": 1 / ranks[0] if ranks else 0}
    for k in (1, 3, 5):
        relevant = [i for i in ranks if i <= k]
        target = min(k, len(gold))
        dcg = sum(1 / math.log2(i + 1) for i in relevant)
        idcg = sum(1 / math.log2(i + 1) for i in range(1, target + 1))
        values.update(
            {
                f"p{k}": len(relevant) / k,
                f"r{k}": len(relevant) / len(gold),
                f"hit{k}": int(bool(relevant)),
                f"complete{k}": int(len(relevant) == len(gold)),
                f"map{k}": sum(j / i for j, i in enumerate(relevant, 1)) / target,
                f"ndcg{k}": dcg / idcg,
            }
        )
    return values


def mean(samples: list[Row]) -> Row:
    return {k: round(statistics.fmean(v[k] for v in samples), 5) for k in samples[0]}


def ms(t: float) -> float:
    return round((perf_counter() - t) * 1000, 4)


def order(scores: np.ndarray) -> np.ndarray:
    return np.argsort(-scores, kind="stable")


def chunks(mode: str, original: list[Row]) -> list[Row]:
    if mode == "whole":
        return original
    parts: list[Row] = []
    for row in original:
        text = row["text"]
        if mode == "paragraph":
            split = text.split("\n\n")
        elif mode.startswith("window"):
            _, size, overlap = mode.split("-")
            step = int(size) - int(overlap)
            split = [text[i : i + int(size)] for i in range(0, len(text), step)]
        else:
            split = re.split(r"(?<=[.!?])\s+", text)
            if mode == "semantic" and len(split) > 1:
                matrix = r.vectors(split, model="e5")
                joined = [split[0]]
                for i in range(1, len(split)):
                    if matrix[i] @ matrix[i - 1] >= 0.83:
                        joined[-1] += " " + split[i]
                    else:
                        joined.append(split[i])
                split = joined
        parts.extend({**row, "text": text} for text in split)
    return parts


def evaluate(examples: list, rows: list[Row], ranks: list[np.ndarray], times: list[float]) -> Row:
    values = []
    raw = []
    for (_, gold), indices, latency in zip(examples, ranks, times, strict=True):
        ids = list(dict.fromkeys(rows[i]["document_id"] for i in indices))
        raw.append({"ids": ids[:5], "ms": round(latency, 4)})
        if gold:
            values.append(metrics(ids, set(gold)))
    return {**mean(values), "p50_ms": round(statistics.median(times), 4), "raw": raw}


def policy(
    examples: list,
    rows: list[Row],
    dataset: list[tuple],
    weight: float,
    threshold: float,
    gap: float | None,
    k: int,
) -> Row:
    contexts = []
    positives = []
    false_positive = 0
    tokens = []
    for (_, labels), (query, dense, bm, _, _) in zip(examples, dataset, strict=True):
        docs = r.rank(rows, query, dense, bm, weight, threshold=threshold, gap=gap, top_k=k)[
            "documents"
        ]
        ids = [doc["document_id"] for doc in docs]
        contexts.append(ids)
        tokens.append(sum(len(r.encoder("e5").tokenizer.encode(r.display(row))) for row in docs))
        hits = len(set(ids) & set(labels))
        if labels:
            positives.append(
                {
                    "context_recall": hits / len(labels),
                    "all_sources": int(hits == len(labels)),
                    "context_precision": hits / max(len(ids), 1),
                    "extra": len(ids) - hits,
                }
            )
        elif ids:
            false_positive += 1
    return dict(
        **mean(positives),
        weight=weight,
        threshold=threshold,
        gap=gap,
        k=k,
        fpr=round(false_positive / (len(examples) - len(positives)), 5),
        mean_tokens_e5=round(statistics.mean(tokens), 1),
        contexts=contexts,
    )


def run(split: str, all_models: bool) -> Row:
    examples = inputs(split)
    rows = r.chunks(CORPUS, r.CONFIG["chunk_chars"])
    result: Row = {
        "split": split,
        "examples": examples,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "onnxruntime": ort.__version__,
        "numpy": np.__version__,
        "config": r.CONFIG,
        "models": r.MODELS,
        "hashes": {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (CORPUS, DEV, EXTRA, Path(__file__), Path(r.__file__))
        },
        "chunks": len(rows),
        "index": {},
        "rankings": {},
        "policies": {},
    }
    rankings = result["rankings"]
    dev = split == "dev"
    variants = [("e5", "whole", True, True)]
    if dev:
        variants += [
            ("e5", mode, True, True)
            for mode in (
                "sentence",
                "paragraph",
                "semantic",
                "window-130-0",
                "window-130-40",
                "window-200-40",
            )
        ]
        variants += [("e5", "whole", False, True), ("e5", "whole", True, False)]
    if all_models:
        variants += [(name, "whole", True, True) for name in ("mini", "bge")]

    for alias, mode, title, rewrite in variants:
        tag = alias + "." + mode + ("" if title else ".body") + ("" if rewrite else ".raw")
        before = perf_counter()
        r.encoder(alias)
        load = ms(before)
        start = perf_counter()
        corpus = chunks(mode, rows)
        text = [r.display(row) if title else row["text"] for row in corpus]
        matrix = r.vectors(text, model=alias)
        result["index"][tag] = {
            "session_ms": load,
            "index_ms": ms(start),
            "chunks": len(corpus),
            "vectors_bytes": matrix.nbytes,
        }
        dataset = []
        for original, _ in examples:
            query = r.rewrite(original) if rewrite else original
            start = perf_counter()
            q = r.vectors([query], query=True, model=alias)[0]
            d = matrix @ q
            td = ms(start)
            start = perf_counter()
            b = r.bm25(query, text)
            dataset.append((query, d, b, td, ms(start)))
        methods = ["dense", "hybrid"]
        if tag == "e5.whole":
            methods += ["bm25", "rrf", "mmr"]
            if all_models:
                methods += ["mmarco", "jina"]
        for method in methods:
            if method in {"mmarco", "jina"}:
                start = perf_counter()
                model = r.encoder(method)
                result["index"][method] = {"session_ms": ms(start)}
            ranks = []
            times = []
            for query, d, b, td, tb in dataset:
                start = perf_counter()
                base_time = (0 if method == "bm25" else td) + (0 if method == "dense" else tb)
                w = r.CONFIG["bm25_weight"] if alias == "e5" else 0.2
                hybrid = d + w * b / (b + 3) if method not in {"dense", "bm25", "rrf"} else d
                if method == "bm25":
                    indices = order(b)
                elif method == "dense":
                    indices = order(d)
                elif method == "rrf":
                    indices = order(
                        1 / (61 + np.argsort(order(d))) + 1 / (61 + np.argsort(order(b)))
                    )
                elif method == "mmr":
                    chosen: list[int] = []
                    sim = matrix @ matrix.T
                    for _ in range(len(rows)):
                        scores = hybrid.copy()
                        if chosen:
                            scores -= 0.2 * sim[:, chosen].max(axis=1)
                            scores[chosen] = -np.inf
                        chosen.append(int(np.argmax(scores)))
                    indices = np.array(chosen)
                elif method in {"mmarco", "jina"}:
                    indices = order(hybrid)
                    pairs = [(query, text[i]) for i in indices[:5]]
                    logits, _ = model.forward(pairs)
                    indices[:5] = indices[:5][order(logits.ravel())]
                else:
                    indices = order(hybrid)
                times.append(base_time + ms(start))
                ranks.append(indices)
            rankings[tag + "." + method] = evaluate(examples, corpus, ranks, times)

        if tag == "e5.whole":
            for w in [0, r.CONFIG["bm25_weight"]]:
                settings: list[tuple[float, float | None, int]] = [
                    (r.CONFIG["min_dense"], None, r.CONFIG["top_k"])
                ]
                if dev:
                    settings.extend(
                        [
                            (0, 2, 1),
                            (0, 2, 2),
                            (0.80, 0.02, 2),
                            (0.825, 0.02, 2),
                            (0.815, 0.01, 2),
                            (0.815, 0.02, 2),
                            (0.815, 0.03, 2),
                            (0.815, 0.04, 3),
                        ]
                    )
                for threshold, gap, k in settings:
                    result["policies"][
                        f"{w}/{threshold}/{gap if gap is not None else 'adaptive'}/{k}"
                    ] = policy(examples, corpus, dataset, w, threshold, gap, k)
            result["distances"] = [
                {
                    row["document_id"]: [round(float(d[i]), 6), round(float(b[i]), 5)]
                    for i, row in enumerate(corpus)
                }
                for _, d, b, _, _ in dataset
            ]
            result["quarantine"] = []
            for query, required in json.loads(EXTRA.read_text(encoding="utf-8"))["quarantine"]:
                d = matrix @ r.vectors([query], query=True, model=alias)[0]
                sample = r.rank(rows, query, d, r.bm25(query, text), 0, threshold=0, gap=2, top_k=3)
                result["quarantine"].append(dict(query=query, required=required, **sample))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=["dev", "validation"], default="dev")
    parser.add_argument("--quick", action="store_true", help="только E5")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = run(args.split, not args.quick)
    out = args.output or ROOT / f"results/benchmarks/retrieval_{args.split}.json"
    out.parent.mkdir(exist_ok=True, parents=True)
    with out.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=1)
    for name, value in report["rankings"].items():
        print(name, *[value[k] for k in ("hit1", "mrr", "r3", "ndcg5", "p50_ms")])
    for name, value in report["policies"].items():
        print(
            name,
            *[
                value[k]
                for k in (
                    "context_recall",
                    "context_precision",
                    "all_sources",
                    "fpr",
                    "mean_tokens_e5",
                )
            ],
        )
