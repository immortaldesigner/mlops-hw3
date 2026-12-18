"""Повтор дополнительной серии вопросов на локальном стенде."""

import argparse
import hashlib
import json
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

import httpx

from nimbus.client import headers, receive
from nimbus.config import API, ROOT

EXPECTED = "0f8dae3873981b14585602c1cc11af8cbd0b9ecd37ad30403864ae48a3174350"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--read", type=Path, help="Получить только уже существующие трассы этой БД")
    args = parser.parse_args()
    source = ROOT / "results/benchmarks/challenge/expectations.json"
    raw = source.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(raw).hexdigest() != EXPECTED:
        raise ValueError("Разметка изменилась")
    if urlparse(API).hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("Нужен локальный запуск")
    questions = json.loads(raw)["questions"]
    saved = (
        [json.loads(line) for line in args.read.read_text(encoding="utf-8").splitlines()]
        if args.read
        else None
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with (
        httpx.Client(base_url=API, trust_env=False, timeout=90) as client,
        args.out.open("x", encoding="utf8") as f,
    ):
        for i, item in enumerate(questions):
            if saved:
                reply = saved[i]
                assert reply["sha256"] == EXPECTED and reply["q"] == item["q"]
            else:
                reply = receive(client, "alice", {"dialog": uuid4().hex, "text": item["q"]})
            trace = (
                client.get("/requests/" + reply["request_id"], headers=headers("alice"))
                .raise_for_status()
                .json()["trace"]
            )
            assert trace["answer"] == reply["text"]
            row = {
                "id": item["id"],
                "q": item["q"],
                "request_id": trace["request_id"],
                "versions": trace["versions"],
                "actions": trace.get("actions"),
                "state": trace["state"],
                "sources": trace["sources"],
                "grounding": trace.get("grounding"),
                "calls": [
                    {"name": call["name"], "args": call["args"], "ok": "result" in call}
                    for call in trace["tools"]
                ],
            }
            if not saved:
                row["response"] = reply
            print(json.dumps(row, ensure_ascii=False), file=f, flush=True)


if __name__ == "__main__":
    main()
