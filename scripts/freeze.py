"""Снимок входов и реально запущенного локального llama.cpp без абсолютных путей."""

import argparse
import hashlib
import json
import platform
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import httpx
import psutil

from nimbus.config import CFG, HOME, LLM, ROOT, read, versions
from scripts.models import CONFIG


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def inventory():
    patterns = [
        "nimbus/*.py",
        "nimbus/*.sql",
        "scripts/*.py",
        "prompts/**/*.md",
        "prompts/*.json",
        "conf/*.json",
        "data/*",
        "tests/*.py",
        "tools/validate_data.py",
        "run.py",
        "Makefile",
        "Dockerfile",
        "docker-compose.yml",
        "uv.lock",
        "pyproject.toml",
        "reports/RUBRIC.md",
    ]
    return {
        p.relative_to(ROOT).as_posix(): sha(p)
        for g in patterns
        for p in sorted(ROOT.glob(g))
        if p.is_file()
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("file", type=Path)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    files = inventory()
    if args.verify:
        before = json.loads(args.file.read_text(encoding="utf-8"))["files"]
        delta = [p for p in set(before) | set(files) if before.get(p) != files.get(p)]
        if delta:
            raise SystemExit("Изменены входы " + ", ".join(sorted(delta)))
        print("Совпали все контрольные суммы", len(files))
        return
    info = json.loads((HOME / "llm.json").read_text())
    proc = psutil.Process(info["pid"])
    if abs(proc.create_time() - info["started"]) > 0.001 or "llama-server" not in proc.name():
        raise ValueError("Запустите локальный профиль через run.py up")
    cmd = proc.cmdline()
    cmd[0] = Path(cmd[0]).name
    weights = Path(cmd[cmd.index("-m") + 1])
    cmd[cmd.index("-m") + 1] = weights.name
    model = CONFIG["models"][CFG["model"]]
    served = (
        httpx.get(LLM + "/v1/models", trust_env=False).raise_for_status().json()["data"][0]["id"]
    )
    if served != CFG["model"] or sha(weights) != model["sha256"]:
        raise ValueError("Запущена другая модель")
    gpu = None
    if shutil.which("nvidia-smi"):
        gpu = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,driver_version,memory.total,compute_cap",
                "--format=csv",
            ],
            text=True,
        ).strip()
    record = {
        "utc": datetime.now(UTC).isoformat(),
        "files": files,
        "versions": versions(),
        "protocol": read("conf/evaluation.json"),
        "llama_build": CONFIG["build"],
        "weights": model,
        "command": cmd,
        "python": platform.python_version(),
        "os": platform.platform(),
        "gpu": gpu,
        "memory_bytes": psutil.virtual_memory().total,
        "cores": psutil.cpu_count(logical=False),
        "threads": psutil.cpu_count(),
    }
    with args.file.open("x", encoding="utf8") as file:
        json.dump(record, file, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
