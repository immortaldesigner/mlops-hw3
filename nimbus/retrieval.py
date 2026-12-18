"""Точный поиск по постоянному индексу векторов PostgreSQL."""

import hashlib
import json
import math
import os
import re
from collections import Counter
from functools import lru_cache
from itertools import batched
from pathlib import Path
from threading import RLock
from time import perf_counter
from typing import Any

import numpy as np
from psycopg import Connection

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "conf/retrieval.json").read_text(encoding="utf-8"))
MODELS = json.loads((ROOT / "conf/retrieval_models.json").read_text(encoding="utf-8"))
Row = dict[str, Any]
_LOAD_LOCK = RLock()


def terms(text: str) -> list[str]:
    """Грубая нормализация русских окончаний без внешнего словаря."""
    words = re.findall(r"[a-zа-я0-9]+", text.lower().replace("ё", "е"))
    stop = {"как", "для", "могу", "можно", "что", "или", "при", "наш", "это", "есть"}
    return [
        w[:5] if "а" <= w[0] <= "я" else w
        for w in words
        if w not in stop and (len(w) >= 3 or any(c.isdigit() for c in w))
    ]


def _fake_vector(text: str) -> np.ndarray:
    values = np.zeros(1024, dtype=np.float32)
    for word in terms(text):
        index = int.from_bytes(hashlib.blake2s(word.encode(), digest_size=2).digest()) % len(values)
        values[index] += 1
    return values


class Encoder:
    def __init__(self, alias: str, threads: int):
        import onnxruntime as ort
        from tokenizers import Padding, Tokenizer, Truncation

        self.alias = alias
        folder = Path(os.environ.get("NIMBUS_RAG_DIR", ROOT / ".models/rag")) / alias
        model = next(f for f in MODELS[alias]["files"] if f.endswith(".onnx"))
        weights = folder / Path(model).name
        if not weights.is_file() or not (folder / "tokenizer.json").is_file():
            raise FileNotFoundError(
                "Нет весов для поиска. Запустите python scripts/retrieval_models.py"
            )
        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json")).compile()
        self.truncation = Truncation(max_length=128 if alias == "mini" else 512)
        self.padding = Padding(pad_id=self.tokenizer.token_to_id("<pad>") or 0)
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self.session = ort.InferenceSession(
            str(weights), options, providers=["CPUExecutionProvider"]
        )
        self.fields = [value.name for value in self.session.get_inputs()]

    def forward(self, inputs: list) -> tuple[np.ndarray, np.ndarray]:
        enc = self.tokenizer.encode_batch(inputs, padding=self.padding, truncation=self.truncation)
        data = {
            "input_ids": np.asarray([s.ids for s in enc], dtype=np.int64),
            "attention_mask": np.asarray([s.attention_mask for s in enc], dtype=np.int64),
            "token_type_ids": np.asarray([s.type_ids for s in enc], dtype=np.int64),
        }
        output = self.session.run(None, {key: data[key] for key in self.fields})[0]
        return np.asarray(output), data["attention_mask"]

    def vectors(self, texts: list[str], query: bool) -> np.ndarray:
        if self.alias == "e5":
            prefix = "query: " if query else "passage: "
            texts = [prefix + text for text in texts]
        output, attention = self.forward(texts)
        if self.alias == "bge":
            return output[:, 0] if output.ndim == 3 else output
        mask = attention[:, :, None].astype(np.float32)
        return (output * mask).sum(axis=1) / mask.sum(axis=1)


@lru_cache(maxsize=2)
def _load(alias: str, threads: int) -> Encoder:
    return Encoder(alias, threads)


def encoder(alias: str) -> Encoder:
    with _LOAD_LOCK:
        return _load(alias, CONFIG["threads"])


def model_name() -> str:
    return "fake" if os.environ.get("NIMBUS_FAKE") == "1" else CONFIG["model"]


def vectors(texts: list[str], *, query: bool = False, model: str | None = None) -> np.ndarray:
    alias = model or model_name()
    if alias == "fake":
        matrix = np.stack([_fake_vector(text) for text in texts])
    else:
        model_session = encoder(alias)
        matrix = np.vstack(
            [model_session.vectors(list(batch), query) for batch in batched(texts, CONFIG["batch"])]
        )
    return matrix / np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-8)


def encode(text: str, *, query: bool = False) -> list[float]:
    return vectors([text], query=query)[0].tolist()


def memory_text(key: str, value: str) -> str:
    label = CONFIG["memory_labels"].get(key, key.replace("_", " "))
    return f"{label} - {value}"


def chunks(path: Path, limit: int) -> list[Row]:
    """Ограничиваем фрагмент границей предложения, затем пробелом или лимитом."""
    if limit <= 0:
        raise ValueError("chunk_chars должен быть положительным")
    current: dict[str, Row] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        doc = json.loads(line)
        if (
            doc["scope"] != "public"
            or doc["status"] != "current"
            or doc.get("tenant_id") is not None
        ):
            continue
        key = doc["document_id"]
        if key in current:
            raise ValueError(f"Две активных версии {key}")
        current[key] = doc
    result = []
    for key, doc in sorted(current.items()):
        text = doc["text"]
        start = 0
        while start < len(text):
            end = min(start + limit, len(text))
            if end < len(text):
                split = text.rfind(". ", start, end)
                if split < start:
                    split = text.rfind(" ", start, end)
                if split >= start:
                    end = split + 1
            if text[start:end].strip():
                result.append(
                    {
                        **doc,
                        "chunk_id": f"{key}:{doc['version']}:{start}",
                        "text": text[start:end],
                        "offset_chars": start,
                    }
                )
            start = end
    return result


def display(row: Row) -> str:
    return f"{row['title']}\n{row['text']}"


def seed(conn: Connection, path: str | Path = ROOT / "data/knowledge.jsonl") -> Row:
    """Замена полного снимка корпуса в транзакции вызывающего кода."""
    start = perf_counter()
    corpus = Path(path)
    sha = hashlib.sha256(corpus.read_bytes()).hexdigest()
    alias = model_name()
    revision = MODELS.get(alias, {}).get("revision", "fake")
    rows = chunks(corpus, CONFIG["chunk_chars"])
    conn.execute("""
        CREATE TABLE IF NOT EXISTS knowledge_chunks(
            document_id text NOT NULL, version integer NOT NULL, chunk_id text PRIMARY KEY,
            offset_chars integer NOT NULL, title text NOT NULL, body text NOT NULL,
            scope text NOT NULL CHECK(scope = 'public'), status text NOT NULL CHECK(status = 'current'),
            source_kind text NOT NULL, embedding real[] NOT NULL,
            model_revision text NOT NULL, corpus_sha256 text NOT NULL)
    """)
    conn.execute("LOCK TABLE knowledge_chunks IN SHARE ROW EXCLUSIVE MODE")
    conn.execute("DELETE FROM knowledge_chunks")
    if rows:
        matrix = vectors([display(row) for row in rows], model=alias)
        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO knowledge_chunks
                (document_id, version, chunk_id, offset_chars, title, body, scope, status,
                 source_kind, embedding, model_revision, corpus_sha256)
                VALUES (%s,%s,%s,%s,%s,%s,'public','current',%s,%s,%s,%s)""",
                [
                    (
                        row["document_id"],
                        row["version"],
                        row["chunk_id"],
                        row["offset_chars"],
                        row["title"],
                        row["text"],
                        row["source_kind"],
                        vector.tolist(),
                        revision,
                        sha,
                    )
                    for row, vector in zip(rows, matrix, strict=True)
                ],
            )
    return {
        "chunks": len(rows),
        "corpus_sha256": sha,
        "embedding_model": alias,
        "index_ms": round((perf_counter() - start) * 1000, 3),
    }


def bm25(query: str, texts: list[str]) -> np.ndarray:
    bag = [Counter(terms(text)) for text in texts]
    size = len(bag)
    average = sum(counts.total() for counts in bag) / size or 1
    scores = np.zeros(size)
    for term in sorted(set(terms(query))):
        df = sum(term in counts for counts in bag)
        if not df:
            continue
        idf = math.log1p((size - df + 0.5) / (df + 0.5))
        for i, counts in enumerate(bag):
            tf = counts[term]
            scores[i] += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * counts.total() / average))
    return scores


def rank(
    rows: list[Row],
    query: str,
    dense: np.ndarray,
    lexical: np.ndarray,
    weight: float,
    *,
    threshold: float,
    gap: float | None,
    top_k: int,
) -> Row:
    scores = dense + weight * lexical / (lexical + 3.0)
    if gap is None:
        compound = re.search(
            r"\b(?:и|также|ещ[её]|сравни\w*|отлич\w*|разниц\w*)\b", query, re.IGNORECASE
        )
        gap = CONFIG["compound_gap" if compound else "max_gap"]
    codes = set(re.findall(r"\bnote[-\u2010\u2011\u2013\u2014 ]?\d+\b", query, flags=re.IGNORECASE))
    wanted = {re.sub(r"\D", "", code) for code in codes}
    result: list[Row] = []
    ranked: list[Row] = []
    blocked: list[str] = []
    best = None
    for i in np.argsort(-scores, kind="stable"):
        row = rows[i]
        if wanted and not wanted.intersection(
            re.findall(r"\bnote-(\d+)\b", display(row), re.IGNORECASE)
        ):
            continue
        key = {k: row[k] for k in ("document_id", "version", "chunk_id")}
        score = float(scores[i])
        if row["source_kind"] != "manual":
            action = "quarantine"
            if wanted:
                blocked.append(row["document_id"])
        elif wanted or dense[i] < threshold:
            action = "insufficient"
        elif len(result) >= top_k or (best is not None and best - score > gap):
            action = "outside_context"
        else:
            action = "context"
            result.append({**key, "title": row["title"], "text": row["text"], "score": score})
            if best is None:
                best = score
        ranked.append(
            {
                **key,
                "score": score,
                "rank": len(ranked) + 1,
                "dense": float(dense[i]),
                "bm25": float(lexical[i]),
                "action": action,
            }
        )
    return {"documents": result, "ranked": ranked, "blocked": blocked}


def rewrite(query: str) -> str:
    """Убираем общий бренд и уточняем термины из пользовательского словаря."""
    cleaned = re.sub(r"\bnimbusdesk\b", "", query, flags=re.IGNORECASE).strip()
    extra = [
        expansion
        for pattern, expansion in CONFIG["expansions"].items()
        if re.search(pattern, cleaned, re.IGNORECASE)
    ]
    return " ".join([cleaned, *extra])


def search(conn: Connection[Row], query: str, *, hybrid: bool = False) -> Row:
    start = perf_counter()
    query = rewrite(query)
    rows = conn.execute(
        """SELECT document_id, version, chunk_id, title, body AS text, source_kind, embedding,
                  model_revision, corpus_sha256 FROM knowledge_chunks
           WHERE scope='public' AND status='current' ORDER BY chunk_id COLLATE "C" """,
        binary=True,
    ).fetchall()
    alias = model_name()
    if any(row["model_revision"] != MODELS.get(alias, {}).get("revision", "fake") for row in rows):
        raise ValueError("Индекс устарел. Повторите seed.")
    before = perf_counter()
    if rows:
        q = vectors([query], query=True)[0]
        after = perf_counter()
        dense = np.asarray([row["embedding"] for row in rows], dtype=np.float32) @ q
        lexical = bm25(query, [display(row) for row in rows])
        result = rank(
            rows,
            query,
            dense,
            lexical,
            CONFIG["bm25_weight"] if hybrid else 0,
            threshold=0.01 if alias == "fake" else CONFIG["min_dense"],
            gap=None,
            top_k=CONFIG["top_k"],
        )
    else:
        after = before
        result = {"documents": [], "ranked": [], "blocked": []}
    end = perf_counter()
    return {
        **result,
        "embedding_ms": (after - before) * 1000,
        "ranking_ms": (end - after) * 1000,
        "retrieval_ms": (end - start) * 1000,
        "corpus_sha256": rows[0]["corpus_sha256"] if rows else "",
    }
