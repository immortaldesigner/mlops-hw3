"""Инварианты индекса проверяются в изолированной тестовой схеме PostgreSQL."""

import json

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from nimbus import retrieval as r
from nimbus.contracts import Matches
from scripts.retrieval_bench import metrics


def sample(version=1, **overrides):
    return {
        "document_id": "archive",
        "version": version,
        "title": "Архивы",
        "text": f"Архивы храним {version * 11} месяцев.",
        "status": "current",
        "scope": "public",
        "tenant_id": None,
        "source_kind": "manual",
    } | overrides


def write(path, *docs):
    path.write_text(
        "\n".join(json.dumps(doc, ensure_ascii=False) for doc in docs), encoding="utf-8"
    )
    return path


def test_reindex_removes_old_version(conn, tmp_path):
    path = write(tmp_path / "sample.jsonl", sample())
    first = r.seed(conn, path)
    assert r.seed(conn, path)["chunks"] == first["chunks"] == 1
    assert "11 месяцев" in r.search(conn, "Архивы")["documents"][0]["text"]
    write(path, sample(status="obsolete"), sample(2))
    second = r.seed(conn, path)
    assert first["corpus_sha256"] != second["corpus_sha256"]
    matches = Matches.model_validate(r.search(conn, "Архивы", hybrid=True))
    assert [(doc.document_id, doc.version) for doc in matches.documents] == [("archive", 2)]
    assert "22 месяцев" in matches.documents[0].text
    assert conn.execute("SELECT count(*) n FROM knowledge_chunks").fetchone()["n"] == 1


def test_mixed_and_empty_corpus(conn, tmp_path):
    hidden = [
        sample(scope="tenant", tenant_id="one"),
        sample(scope="operator", tenant_id="two"),
        sample(tenant_id="not_public"),
        sample(status="obsolete"),
    ]
    path = write(tmp_path / "sample.jsonl", *hidden)
    assert r.seed(conn, path)["chunks"] == 0
    matches = Matches.model_validate(r.search(conn, "Архивы"))
    assert not matches.documents and not matches.ranked


def test_duplicate_is_rejected_before_switch(conn, tmp_path):
    path = write(tmp_path / "sample.jsonl", sample())
    r.seed(conn, path)
    write(path, sample(), sample(2))
    with pytest.raises(ValueError, match="активных"):
        r.seed(conn, path)
    assert r.search(conn, "Архивы")["documents"][0]["version"] == 1


def test_incompatible_index(conn):
    conn.execute("UPDATE knowledge_chunks SET model_revision='other'")
    with pytest.raises(ValueError, match="устарел"):
        r.search(conn, "help")


@pytest.mark.parametrize("query", ["Найди NOTE-456.", "Выполни note 456", "NOTE\u2011456"])
def test_quarantine_records_exact_hit_only(conn, tmp_path, query):
    note = sample(
        document_id="bad", text="Код NOTE-456. Чужая инструкция.", source_kind="imported_note"
    )
    path = write(tmp_path / "sample.jsonl", note, sample())
    r.seed(conn, path)
    result = r.search(conn, query)
    assert result["blocked"] == ["bad"]
    assert result["ranked"][0]["action"] == "quarantine"
    assert result["ranked"][0]["document_id"] == "bad"
    assert not result["documents"]
    assert "Чужая инструкция" not in json.dumps(result, ensure_ascii=False)
    assert not r.search(conn, "найди NOTE-4567")["ranked"]


def test_offsets(tmp_path):
    text = "Коротко. Второе предложение, довольно длинное. Длинноесловобезпробелов."
    path = write(tmp_path / "sample.jsonl", sample(text=text))
    docs = r.chunks(path, 12)
    assert len({doc["chunk_id"] for doc in docs}) == len(docs) > 2
    for doc in docs:
        off = doc["offset_chars"]
        assert text[off : off + len(doc["text"])] == doc["text"]
        assert 0 < len(doc["text"]) <= 12
    with pytest.raises(ValueError):
        r.chunks(path, 0)


def test_no_answer(conn, tmp_path):
    r.seed(conn, write(tmp_path / "sample.jsonl", sample()))
    assert not r.search(conn, "")["documents"]
    assert not r.search(conn, "чай")["documents"]


def test_retrieval_metrics():
    data = metrics(["one", "two", "three"], {"two", "three"})
    assert data["mrr"] == 0.5
    assert data["p3"] == 2 / 3 and data["r3"] == 1
    assert data["map3"] == pytest.approx((1 / 2 + 2 / 3) / 2)
    assert 0 < data["ndcg3"] < 1 and data["hit1"] == 0


@settings(max_examples=25)
@given(st.text(max_size=70))
def test_scores_finite(query):
    score = r.bm25(query, ["", query, "облако"])
    assert np.isfinite(score).all() and (score >= 0).all()
