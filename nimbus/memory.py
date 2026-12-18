"""Полный векторный поиск в пределах владельца, с проверкой версии."""

import re

from .config import CFG
from .retrieval import CONFIG, encode, memory_text
from .storage import connect


def change(user: str, key: str, value: str | None):
    vec = encode(memory_text(key, value)) if value else None
    with connect() as db:
        row = db.execute(
            """INSERT INTO facts(owner_id,key,version,value) VALUES (%s,%s,1,%s)
           ON CONFLICT(owner_id,key) DO UPDATE SET value=excluded.value, version=facts.version+1,changed=now()
           RETURNING key,version,value""",
            (user, key, value),
        ).fetchone()
        # При удалении сохраняем прежний вектор для испытания отстающего индекса.
        if vec is not None:
            db.execute(
                "INSERT INTO memory_index VALUES(%s,%s,%s,%s)", (user, key, row["version"], vec)
            )
            db.execute(
                "DELETE FROM memory_index WHERE owner_id=%s AND key=%s AND version<%s",
                (user, key, row["version"]),
            )
        return row


TOPICS = (
    r"\bзаметк|\bnotes?\b",
    r"\b(?:ос|os|платформ\w*)\b|операционн\w* систем",
    r"(?:формат|стил|вид)\w*.{0,15}(?:инструкц|ответ)|\bstyle\b",
    r"\bязык|\blanguage\b",
    r"\bрегион|\bregion\b",
    r"\bтариф|\bplan\b",
)
PLATFORMS = r"\b(?:linux|линукс|macos|windows|android|ios|ubuntu|debian|freebsd)\b"


def select_topic(question: str, keys: set[str], rows: list[dict]) -> list[dict]:
    # Упомянутый ключ важнее близости векторов, даже если его значение уже удалено.
    exact = {
        key
        for key in keys
        if re.search(r"(?<!\w)" + re.escape(key) + r"(?!\w)", question, re.IGNORECASE)
    }
    if exact:
        return [r for r in rows if r["key"] in exact]
    named = re.search(r"\bключ\w*\s+[«\"']?([\w.-]+)", question, re.IGNORECASE)
    if named:
        return [r for r in rows if r["key"] == named.group(1).rstrip(".")]
    topics = [p for p in TOPICS if re.search(p, question, re.IGNORECASE)]
    if not topics:
        return rows
    pattern = "|".join(topics)
    preferred = [r for r in rows if re.search(pattern, memory_text(r["key"], ""), re.IGNORECASE)]
    if preferred:
        return preferred
    # Свободная формулировка «команды для Linux» может задавать и формат, и ОС.
    if TOPICS[1] in topics or TOPICS[2] in topics:
        pattern += "|" + PLATFORMS
    return [r for r in rows if re.search(pattern, r["value"], re.IGNORECASE)]


def recall(user: str, question: str, explicit: bool = False):
    with connect() as db:
        rows = db.execute(
            """SELECT f.key,f.value,f.version,i.embedding FROM memory_index i
            JOIN facts f USING(owner_id,key,version)
            WHERE f.owner_id=%s AND f.value IS NOT NULL ORDER BY changed DESC""",
            (user,),
        ).fetchall()
        if explicit and rows:
            owner_keys = db.execute("SELECT key FROM facts WHERE owner_id=%s", (user,))
            keys = {row["key"] for row in owner_keys} | set(CONFIG["memory_labels"])
            rows = select_topic(question, keys, rows)
    if not rows:
        return []
    query = encode(question, query=True)
    for row in rows:
        vec = row.pop("embedding")
        similarity = sum(a * b for a, b in zip(query, vec, strict=True))
        match = row["key"].lower() in question.lower()
        row["score"] = round(similarity + 0.25 * match, 6)
    rows.sort(key=lambda r: r["score"], reverse=True)
    return [r for r in rows if explicit or r["score"] >= CFG.get("memory_threshold", 0.85)][
        : CFG["memory_k"]
    ]


def get(user, key):
    with connect() as db:
        return db.execute(
            "SELECT key,value,version FROM facts WHERE owner_id=%s AND key=%s AND value IS NOT NULL",
            (user, key),
        ).fetchone()
