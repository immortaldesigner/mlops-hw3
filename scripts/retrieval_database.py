"""Проверка поиска с реальной БД и эмбеддингами. Все изменения откатываются."""

import argparse
import hashlib
import json
import statistics
import sys
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from nimbus import retrieval as r
from nimbus import storage
from scripts.retrieval_bench import inputs


def run() -> dict:
    if r.model_name() == "fake":
        raise RuntimeError("Уберите NIMBUS_FAKE для измерений")
    with storage.connect() as conn:
        namespace = sql.Identifier("retrieval_" + uuid4().hex)
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(namespace))
        conn.execute(sql.SQL("SET LOCAL search_path={}").format(namespace))
        seeds = [r.seed(conn), r.seed(conn)]
        index = conn.execute("""
            SELECT count(*) n, count(DISTINCT document_id) docs,
                   sum(pg_column_size(embedding)) vector_bytes,
                   pg_total_relation_size('knowledge_chunks') total_bytes
            FROM knowledge_chunks
        """).fetchone()
        rounds = []
        for binary in (False, True, True, False):
            times = []
            for _ in range(60):
                start = perf_counter()
                rows = conn.execute("SELECT * FROM knowledge_chunks", binary=binary).fetchall()
                times.append(round((perf_counter() - start) * 1000, 4))
                assert len(rows) == seeds[-1]["chunks"] and rows[0]["embedding"]
            rounds.append(
                {"binary": binary, "times_ms": times, "median_ms": statistics.median(times)}
            )
        queries = []
        for q, required in inputs("dev"):
            for hybrid in (False, True):
                result = r.search(conn, q, hybrid=hybrid)
                ids = [doc["document_id"] for doc in result["documents"]]
                queries.append(
                    {
                        "query": q,
                        "expected": required,
                        "hybrid": hybrid,
                        "context": ids,
                        "exact": set(required) == set(ids),
                        "retrieval_ms": result["retrieval_ms"],
                        "embedding_ms": result["embedding_ms"],
                        "ranking_ms": result["ranking_ms"],
                    }
                )
        conn.rollback()
    return {
        "seeds": seeds,
        "index": index,
        "rounds": rounds,
        "queries": queries,
        "model": r.MODELS[r.model_name()],
        "config": r.CONFIG,
        "hashes": {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (Path(__file__), Path(r.__file__))
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=ROOT / "results/benchmarks/retrieval_database.json"
    )
    args = parser.parse_args()
    measured = run()
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(measured, out, ensure_ascii=False, indent=1)
    print(measured["seeds"], measured["index"])
    print([x["median_ms"] for x in measured["rounds"]])
    for flag in (False, True):
        group = [q for q in measured["queries"] if q["hybrid"] == flag]
        print(
            flag,
            sum(q["exact"] for q in group),
            len(group),
            statistics.median(q["retrieval_ms"] for q in group),
        )
