"""Единая точка входа Windows/Linux. Пример: python run.py test."""

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "task",
        choices=[
            "setup",
            "models",
            "up",
            "health",
            "seed",
            "test",
            "eval",
            "dev",
            "load",
            "demo",
            "down",
            "env",
        ],
    )
    parser.add_argument(
        "--config", default=os.getenv("CONFIG", "baseline"), choices=["baseline", "candidate"]
    )
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--cpu", action="store_true")
    parser.add_argument("--out")
    a = parser.parse_args()
    os.environ.update(CONFIG=a.config, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    if a.task == "setup":
        subprocess.run(["uv", "sync", "--locked", "--python", "3.12"], check=True)
    python = ROOT / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    if not python.is_file():
        raise SystemExit("Выполните python run.py setup")
    subprocess.run([str(python), "-m", "nimbus.manage", *sys.argv[1:]], check=True)


if __name__ == "__main__":
    main()
