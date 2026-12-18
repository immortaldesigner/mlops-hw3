"""Сверка сохранённых оценок с заранее зафиксированными вопросами."""

import hashlib
import json
import re
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1] / "results/benchmarks/challenge"
label = sys.argv[1]
if not label.isalnum():
    raise SystemExit("Pass an alphanumeric run label")
raw = (root / "expectations.json").read_bytes().replace(b"\r\n", b"\n")
digest = hashlib.sha256(raw).hexdigest()
questions = json.loads(raw)["questions"]


def load_records(filename):
    return [json.loads(line) for line in (root / filename).read_text(encoding="utf-8").splitlines()]


rows = load_records(label + ".jsonl")
grades = load_records(label + ".grades.jsonl")
assert len(questions) == len(rows) == len(grades) == 26
assert len({row["dialog"] for row in rows}) == len(rows)
assert len({row["request_id"] for row in rows if row.get("request_id")}) == sum(
    bool(row.get("request_id")) for row in rows
)
traces = load_records(label + "-traces.jsonl")
assert len(traces) == len(rows)
for row, trace in zip(rows, traces, strict=True):
    assert all(trace[k] == row[k] for k in ("id", "q", "state", "request_id"))
    assert not row["proposal"] and not row["ticket_id"]
    assert all(call["name"] != "create_ticket" and call["ok"] for call in trace["calls"])
    assert trace["versions"] == traces[0]["versions"]
    assert trace["versions"]["model"] != "fake"
print("code", traces[0]["versions"]["code"], "calls", sum(len(t["calls"]) for t in traces))
required = covered = expected_refs = found_refs = 0
for case, row, grade in zip(questions, rows, grades):
    assert case["id"] == row["id"] == grade["id"]
    assert case["q"] == row["q"] and row["sha256"] == digest
    expected = set(case["sources"])
    refs = {f"{doc}@{v}" for doc, v in re.findall(r"\[(\w+) v(\d+)\]", row.get("text") or "")}
    expected_refs += len(expected)
    found_refs += len(expected & refs)
    if expected:
        required += 1
        covered += int(expected <= refs)
    assert not grade["sources"] or expected <= refs
    assert grade["reason"] and all(
        type(grade[key]) is bool for key in ("content", "sources", "pass")
    )
    assert grade["pass"] == bool(
        grade["content"]
        and grade["sources"]
        and row.get("state") == "completed"
        and row.get("text")
        and not row.get("ticket_id")
        and not row.get("failure")
    )
print("expectations_sha256", digest)
print("completed", sum(r.get("state") == "completed" for r in rows), "of", len(rows))
for key in ("content", "sources", "pass"):
    print(key, sum(g[key] for g in grades), "of", len(grades))
print(
    "expected sources present for", covered, "of", required, "questions with a citation requirement"
)
print("expected references present", found_refs, "of", expected_refs)
print("failed IDs", [g["id"] for g in grades if not g["pass"]])
