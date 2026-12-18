"""Ошибки единичных попыток и аудит необязательного TTFT."""

import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest

from nimbus import config, evaluate
from scripts import audit


class OfflineMonitor:
    samples = ()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


@pytest.fixture
def offline(monkeypatch):
    monkeypatch.setattr(evaluate, "Monitor", OfflineMonitor)
    monkeypatch.setattr(
        evaluate, "snapshot", lambda: {"tickets": [], "facts": [], "proposals": [], "requests": 0}
    )


def dev_steps():
    rows = (config.ROOT / "data/cases_dev.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(row) for row in rows]


def test_interrupted_case_is_preserved_once(offline, tmp_path, monkeypatch):
    trial = SimpleNamespace(reset=Mock(return_value={}), http=Mock())
    cases = dev_steps()[:2]
    cases[0]["steps"].append(cases[1]["steps"][0])
    partial = {
        "request_id": "first",
        "duration_ms": 8.0,
        "state": "error",
        "text": "часть",
        "ttft_ms": 3.2,
        "error": "ReadError",
    }
    complete = partial | {"request_id": "second", "state": "completed", "text": "полностью"}
    receive = Mock(side_effect=[evaluate.InterruptedStream(partial), complete])
    monkeypatch.setattr(evaluate, "receive", receive)
    trial.http.get.side_effect = [
        httpx.ConnectError("unavailable"),
        httpx.Response(
            200,
            json={"trace": {"tools": [], "sources": []}},
            request=httpx.Request("GET", "http://local"),
        ),
    ]
    evaluate.run_cases(trial, cases, tmp_path)
    assert receive.call_count == trial.reset.call_count == 2
    first = tmp_path / "dev-01.json"
    steps = audit.read(first)["steps"]
    assert steps[0]["response"] == partial and steps[0]["error"] == "ReadError"
    assert steps[0]["trace_error"] == "ConnectError"
    assert steps[1]["skipped"] == "prior_failure"
    assert audit.read(tmp_path / "dev-02.json")["steps"][0]["response"] == complete
    for damaged in [
        audit.read(first),
        {"case": "dev-01", "steps": []},
        {"case": "dev-01", "steps": [steps[0] | {"trace": {"state": "storage_error"}}]},
    ]:
        first.write_text(json.dumps(damaged), encoding="utf-8")
        assert audit.inspect_case(first, cases[0], {"versions": {}})["errors"]


def test_failed_reset_stops_and_persists(offline, tmp_path):
    trial = SimpleNamespace(reset=Mock(side_effect=RuntimeError("failed reset")))
    with pytest.raises(RuntimeError, match="dev-01"):
        evaluate.run_cases(trial, dev_steps()[:2], tmp_path)
    saved = audit.read(tmp_path / "dev-01.json")
    assert saved["stop"] and saved["steps"][0]["skipped"] == "reset_error"
    assert trial.reset.call_count == 1 and not (tmp_path / "dev-02.json").exists()


def test_memory_failure_does_not_repeat(offline):
    case = next(c for c in dev_steps() if c["case_id"] == "dev-12")
    trial = SimpleNamespace(reset=Mock(return_value={}), http=Mock())
    trial.http.put.side_effect = httpx.ReadTimeout("down")
    result = evaluate.scenario(trial, case)
    assert trial.http.put.call_count == 1
    assert "after" in result and result["steps"][0]["error"] == "ReadTimeout"
    assert all(s["skipped"] for s in result["steps"][1:])


def manifest(profile, mode, c=1):
    settings = {"model": "fixture", "hybrid": profile == "candidate"}
    versions = {
        "profile": profile,
        "config": config.digest(settings),
        "model": settings["model"],
        "code": "fixture",
    }
    return {
        "protocol": evaluate.PROTOCOL,
        "mode": mode,
        "concurrency": c,
        "config": settings,
        "versions": versions,
    }


@pytest.mark.parametrize("failure", ["manifest", "ratio", "timeout", "warmup"])
def test_load_without_text_and_mixed_results(offline, tmp_path, monkeypatch, failure):
    def no_text(*args):
        return {
            "request_id": uuid4().hex,
            "text": "",
            "state": "timeout",
            "duration_ms": 1.0,
            "ttft_ms": None,
        }

    monkeypatch.setattr(evaluate, "receive", no_text)
    trial = SimpleNamespace(reset=Mock(), http=Mock())
    for c in (1, 4, 8):
        folder = tmp_path / "load" / str(c)
        folder.mkdir(parents=True)
        evaluate.save(folder / "manifest.json", manifest("candidate", "load", c))

        def offline_trace(path, root=folder, **kwargs):
            assert len(audit.read(root / "client.json.pending")) == 10
            raise httpx.ConnectError("trace transport")

        trial.http.get.side_effect = offline_trace
        evaluate.load_test(trial, c, folder)
        assert not (folder / "client.json.pending").exists()
        rows = audit.read(folder / "requests.json")
        assert len(rows) == 10 and all(r["trace_error"] == "ConnectError" for r in rows)
        assert audit.read(folder / "summary.json")["ttft_ms"] == {}
    audit.check_load(tmp_path)
    path = tmp_path / "load/4/summary.json"
    if failure == "manifest":
        path = path.with_name("manifest.json")
        changed = manifest("baseline", "load", 4)
    else:
        field = {"ratio": "error_rate", "timeout": "timeouts", "warmup": "warmup"}[failure]
        changed = audit.read(path) | {field: 0}
    path.write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(ValueError):
        audit.check_load(tmp_path)
