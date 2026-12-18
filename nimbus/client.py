"""Консольный клиент и единый измеритель клиентского TTFT."""

import argparse
import json
from time import perf_counter
from uuid import uuid4

import httpx

from .config import API, token


def headers(uid):
    return {"Authorization": "Bearer " + token(uid)}


class InterruptedStream(RuntimeError):
    def __init__(self, result):
        super().__init__("Поток оборван до finish")
        self.result = result


def receive(client, uid, body, *, show=False):
    endpoint = "/confirm" if "proposal_id" in body else "/chat"
    start = perf_counter()
    result: dict = {"text": "", "ttft_ms": None, "events": []}
    try:
        with client.stream(
            "POST", endpoint, json=body, headers=headers(uid), timeout=90
        ) as response:
            response.raise_for_status()
            read_events(response, result, start, show)
    except (httpx.TransportError, json.JSONDecodeError, KeyError, TypeError, AttributeError) as exc:
        result.update(state="error", error=type(exc).__name__)
        raise InterruptedStream(result) from exc
    finally:
        result["duration_ms"] = round((perf_counter() - start) * 1000, 3)
    if "state" not in result:
        result.update(state="error", error="InterruptedStream")
        raise InterruptedStream(result)
    return result


def read_events(response, result, start, show):
    kind = ""
    for line in response.iter_lines():
        if line.startswith("event:"):
            kind = line[6:].strip()
        if not line.startswith("data:"):
            continue
        data = json.loads(line[5:])
        t = round((perf_counter() - start) * 1000, 3)
        result["events"].append([kind, t])
        if kind == "start":
            result["request_id"] = data["request_id"]
        elif kind == "text":
            if data["text"].strip() and result["ttft_ms"] is None:
                result["ttft_ms"] = t
            result["text"] += data["text"]
            if show:
                print(data["text"], end="", flush=True)
        elif kind == "proposal":
            result["proposal"] = data
            if show:
                print("\nID проекта", data["id"])
        elif kind == "finish":
            result.update(data)
            if show:
                print("\n", data["state"], data["request_id"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action", choices=["chat", "confirm", "remember", "forget", "read", "status"]
    )
    parser.add_argument("name", help="Диалог, ключ памяти или идентификатор запроса")
    parser.add_argument("value", nargs="?")
    parser.add_argument("--user", default="alice")
    parser.add_argument("--key", default=uuid4().hex)
    a = parser.parse_args()
    with httpx.Client(base_url=API, trust_env=False, timeout=60) as client:
        if a.action in {"chat", "confirm"}:
            body = (
                {"text": a.value}
                if a.action == "chat"
                else {"proposal_id": a.value, "idempotency_key": a.key}
            )
            receive(client, a.user, dict(dialog=a.name, **body), show=True)
        else:
            method = {"remember": "PUT", "forget": "DELETE"}.get(a.action, "GET")
            path = "/requests/" if a.action == "status" else "/memory/"
            r = client.request(
                method,
                path + a.name,
                headers=headers(a.user),
                json={"value": a.value} if method == "PUT" else None,
            )
            print(json.dumps(r.raise_for_status().json(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
