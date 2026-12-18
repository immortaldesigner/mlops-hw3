"""Клиент сохраняет полученные данные даже при обрыве потока."""

import json
from types import SimpleNamespace

import httpx
import pytest

from nimbus import api, evaluate


@pytest.mark.parametrize("abrupt", [False, True])
def test_interrupted_metrics(tmp_path, monkeypatch, abrupt):
    def frames():
        yield api.event("start", {"request_id": "test"}).encode()
        yield api.event("text", {"text": " "}).encode()
        yield api.event("text", {"text": "ответ"}).encode()
        if abrupt:
            raise httpx.ReadError("controlled disconnect")

    class NoGpu:
        samples = ()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(evaluate, "Monitor", NoGpu)
    monkeypatch.setattr(evaluate, "PROTOCOL", {"load": ["вопрос"]})
    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=frames()))
    with httpx.Client(base_url="http://test", transport=transport) as http:
        evaluate.load_test(SimpleNamespace(reset=lambda: None, http=http), 1, tmp_path)
    row = json.loads((tmp_path / "requests.json").read_text(encoding="utf-8"))[0]
    assert row["state"] != "completed"
    assert row["ttft_ms"] is not None
    assert row["ttft_ms"] == row["events"][2][1] <= row["duration_ms"]
    assert row["text"] == " ответ" and row["request_id"] == "test"
