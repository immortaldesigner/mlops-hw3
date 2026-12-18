"""Снимок состояния после одного demo в новой учебной БД и сравнение при повторе."""

import argparse
import json
from pathlib import Path
from urllib.parse import urlparse

import httpx

from nimbus.client import headers
from nimbus.config import API, digest, versions
from nimbus.storage import connect


def snapshot():
    with connect() as db:
        db.execute("SET TRANSACTION READ ONLY")
        requests = db.execute(
            "SELECT id, dialog, state, trace->>'ticket_id' AS returned "
            "FROM requests ORDER BY started, id"
        ).fetchall()
        messages = db.execute(
            "SELECT request_id, role, content FROM messages ORDER BY request_id, role"
        ).fetchall()
        tickets = db.execute(
            "SELECT id, owner_id, proposal, payload FROM tickets ORDER BY id"
        ).fetchall()
        dialogs = db.execute(
            "SELECT owner_id, dialog FROM dialogs ORDER BY owner_id, dialog"
        ).fetchall()
        chunks = db.execute(
            "SELECT count(*) n, count(DISTINCT chunk_id) unique_ids FROM knowledge_chunks"
        ).fetchone()
        projects = [t for t in tickets if t["proposal"]]
        assert len(tickets) == 4 and len(projects) == 1 and projects[0]["owner_id"] == "alice"
        assert len(messages) == 8 and len(requests) == 6 and len(dialogs) == 2
        assert [r["returned"] for r in requests if r["returned"]] == [projects[0]["id"]] * 2
        assert chunks["n"] == chunks["unique_ids"] == 19
    if urlparse(API).hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("Ожидается локальный учебный API")
    with httpx.Client(
        base_url=API, headers=headers("alice"), trust_env=False, timeout=10
    ) as client:
        health = client.get("/health").raise_for_status().json()
        assert health["llm"] and health["domain"] and health["versions"] == versions()
        fact = client.get("/memory/client_os").raise_for_status().json()
        assert "linux" in fact["value"].lower()
        for row in requests:
            result = client.get("/requests/" + row["id"]).raise_for_status().json()
            assert result["state"] == row["state"] == "completed"
    return {
        "tickets": len(tickets),
        "messages": len(messages),
        "dialogs": len(dialogs),
        "ticket_id": projects[0]["id"],
        "requests": requests,
        "chunks": chunks,
        "messages_sha256": digest(messages),
        "tickets_sha256": digest(tickets),
        "dialogs_sha256": digest(dialogs),
        "health": health,
        "fact": fact,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--compare", type=Path)
    args = parser.parse_args()
    state = snapshot()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("x", encoding="utf-8") as file:
        json.dump(state, file, ensure_ascii=False, indent=2)
    if args.compare:
        before = json.loads(args.compare.read_text(encoding="utf-8"))
        if before != state:
            raise SystemExit("Обнаружены различия между снимками")
        print("Состояние и контрольные суммы совпали")
    print(
        "Тикет", state["ticket_id"], "обращений", state["tickets"], "сообщений", state["messages"]
    )


if __name__ == "__main__":
    main()
