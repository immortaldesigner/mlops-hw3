"""Сверить сохранённые результаты без запуска модели, контейнеров и базы данных."""

import hashlib
import json
import subprocess
import sys
from datetime import datetime

from nimbus.config import ROOT
from tools.restore_protocol import PUNCTUATION, original_bytes, recorded_manifest

DATA = ROOT / "results"


def read(path):
    return json.loads(path.read_bytes())


def run(*args):
    subprocess.run([sys.executable, *args], cwd=ROOT, check=True)


def check_publication(meta, final):
    """Сверяет хеши отредактированных файлов и манифест, записанный при запуске."""
    changed = {
        "reports/RUBRIC.md",
        "scripts/audit.py",
        "scripts/retrieval_bench.py",
        "scripts/screen_summary.py",
    }
    if final:
        changed.update(PUNCTUATION.keys() & meta["files"].keys())
    assert set(meta["publication"]["original_files"]) == changed
    for name in changed:
        data = (ROOT / name).read_bytes() if final else original_bytes(name)
        assert hashlib.sha256(data).hexdigest() == meta["files"][name]
    record = json.loads(recorded_manifest(meta))
    if final:
        for name in PUNCTUATION.keys() & record["files"].keys():
            if name != "scripts/audit.py":
                assert hashlib.sha256(original_bytes(name)).hexdigest() == record["files"][name]


def check_records():
    """Проверяет обратимость замены и привязку исходных оценок к каждой попытке."""
    for name in PUNCTUATION:
        original_bytes(name)
    for path in DATA.rglob("review.json"):
        review = json.loads(original_bytes(path.relative_to(ROOT).as_posix()))
        for case, mark in review.items():
            attempt = path.with_name(case + ".json")
            data = original_bytes(attempt.relative_to(ROOT).as_posix())
            assert hashlib.sha256(data).hexdigest() == mark["sha256"], attempt


def main():
    if not __debug__:
        raise SystemExit("Для проверки запустите Python без флага -O")
    run("tools/validate_data.py")
    run("-m", "scripts.freeze", "results/final.json", "--verify")
    check_records()
    seen = set()
    for folder, snapshot in [
        ("", "freeze"),
        ("recheck", "verified"),
        ("current", "current"),
        ("release", "release"),
        ("final", "final"),
    ]:
        directory = DATA / folder
        meta = read(DATA / (snapshot + ".json"))
        check_publication(meta, snapshot == "final")
        stamp = datetime.fromisoformat(meta["utc"])
        print("\n", snapshot, meta["versions"]["code"][:12], flush=True)
        for profile in ("baseline", "candidate"):
            loc = directory / profile
            info = read(loc / "manifest.json")
            assert (loc / "review.json").is_file()
            assert meta["protocol"] == info["protocol"]
            assert stamp <= datetime.fromisoformat(info["utc"])
            for key, value in meta["versions"].items():
                if profile == "baseline" or key not in {"profile", "config"}:
                    assert info["versions"][key] == value, (profile, key)
            for case in info["protocol"]["cases"]:
                for s in read(loc / (case + ".json"))["steps"]:
                    if "response" in s:
                        rid = s["response"]["request_id"]
                        assert rid not in seen
                        seen.add(rid)
        for c in ("1", "4", "8"):
            for r in read(directory / "load" / c / "requests.json"):
                assert r["request_id"] not in seen
                seen.add(r["request_id"])
        run("-m", "scripts.audit", str(directory))
    assert len(seen) == 300
    print("Различных ID оценки и нагрузки без прогрева", len(seen), flush=True)
    for checkpoint in ("current", "release", "final"):
        checks = DATA / "checks" / checkpoint
        assert read(checks / "initial.json") == read(checks / "after.json")
        live = read(checks / "live.json")["baseline"]
        assert live["disconnect"]["state"] == "cancelled" and live["messages_cancelled"] == 0
        assert live["next_request"]["state"] == "completed"
    for label in ("initial", "repeat", "delivery", "release"):
        run("tools/check_challenge.py", label)
    print("Сверены манифесты, аудиты, сохранность БД и дополнительные вопросы.")


if __name__ == "__main__":
    main()
