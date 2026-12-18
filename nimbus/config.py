"""Настройки относительно корня проекта. Секреты генерирует bootstrap."""

import hashlib
import json
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
HOME = Path(os.getenv("NIMBUS_HOME", ROOT / ".local")).resolve()
load_dotenv(HOME / ".env")


def read(name: str):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


STATE = read("data/service_state.json")
PROFILE = os.getenv("CONFIG", "baseline")
if PROFILE not in {"baseline", "candidate"}:
    raise ValueError("CONFIG должен быть baseline либо candidate")
CFG = read("conf/runtime.json") | read(f"conf/{PROFILE}.json")
FAKE = os.getenv("NIMBUS_FAKE") == "1"
SPACE = os.getenv("NIMBUS_SPACE", "desk")
DB = os.getenv("DATABASE_URL", "")
API = os.getenv("AGENT_URL", "http://127.0.0.1:18000")
DOMAIN = os.getenv("DOMAIN_URL", "http://127.0.0.1:18001")
LLM = os.getenv("LLM_URL", "http://127.0.0.1:18080")


def token(user: str) -> str:
    return os.environ["TOKEN_" + user.upper()]


def digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def versions():
    def sha(*patterns):
        h = hashlib.sha256()
        for pattern in patterns:
            for p in sorted(ROOT.glob(pattern)):
                h.update(p.relative_to(ROOT).as_posix().encode())
                h.update(p.read_bytes().replace(b"\r\n", b"\n"))
        return h.hexdigest()

    return {
        "code": sha("nimbus/*.py", "nimbus/*.sql"),
        "tools": sha("nimbus/contracts.py"),
        "prompts": sha("prompts/*.md", "prompts/plan.json"),
        "corpus": sha("data/knowledge.jsonl"),
        "settings": sha("conf/*.json"),
        "dependencies": sha("uv.lock"),
        "config": digest(CFG),
        "profile": PROFILE,
        "model": "fake" if FAKE else CFG["model"],
    }
