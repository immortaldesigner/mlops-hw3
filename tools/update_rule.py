"""Замена учебного правила при работающем агенте с настоящим E5 и локальной LLM."""

import argparse
import hashlib
import json
from pathlib import Path

from nimbus import retrieval, storage
from nimbus.client import headers, receive
from nimbus.stand import Trial


def document(version, pages):
    return {
        "document_id": "qa_print",
        "version": version,
        "title": "Печать буклетов",
        "text": f"Печать буклетов ограничена {pages} страницами.",
        "scope": "public",
        "tenant_id": None,
        "status": "current",
        "source_kind": "manual",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    out = parser.parse_args().out
    out.mkdir(parents=True, exist_ok=False)
    question = "Сколько страниц допускает печать буклетов?"
    with Trial() as trial:
        trial.reset()
        for version, pages in enumerate((211, 318), 1):
            docs = [
                document(version, pages),
                dict(document(9, 765), document_id="local", scope="private"),
            ]
            if version == 2:
                docs.append(dict(document(1, 211), status="retired"))
            src = out / f"rule-{version}.jsonl"
            src.write_bytes(
                "".join(json.dumps(d, ensure_ascii=False) + "\n" for d in docs).encode()
            )
            digest = hashlib.sha256(src.read_bytes()).hexdigest()
            with storage.connect() as db:
                assert db.execute("SELECT current_schema() s").fetchone()["s"] == trial.space
                first = retrieval.seed(db, src)
                repeated = retrieval.seed(db, src)
                chunks = db.execute(
                    "SELECT document_id,version,body,corpus_sha256 FROM knowledge_chunks"
                ).fetchall()
            r = receive(trial.http, "alice", {"text": question, "dialog": f"print{version}"})
            trace = (
                trial.http.get("/requests/" + r["request_id"], headers=headers("alice"))
                .raise_for_status()
                .json()["trace"]
            )
            record = {
                "question": question,
                "fixture_sha256": digest,
                "first": first,
                "repeated": repeated,
                "chunks": chunks,
                "response": r,
                "trace": trace,
            }
            (out / f"answer-{version}.json").write_text(
                json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print(version, r["text"], flush=True)
            assert chunks == [
                {
                    "document_id": "qa_print",
                    "version": version,
                    "body": docs[0]["text"],
                    "corpus_sha256": digest,
                }
            ]
            assert trace["versions"]["model"] != "fake" and trace["state"] == "completed"
            assert trace["answer"] == r["text"] and str(pages) in r["text"]
            assert "765" not in r["text"] and (version == 1 or "211" not in r["text"])
            assert (
                trace["sources"] == [f"qa_print v{version}"]
                and f"[qa_print v{version}]" in r["text"]
            )


if __name__ == "__main__":
    main()
