"""Загрузка проверенных GGUF и запуск локального OpenAI-совместимого сервера."""

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "conf/models.json").read_text(encoding="utf-8"))
CACHE = Path(os.environ.get("NIMBUS_LLM_DIR", ROOT / ".models/llm")).resolve()


def verify(path: Path, entry: dict) -> bool:
    if not path.exists() or path.stat().st_size != entry["size"]:
        return False
    with path.open("rb") as fp:
        return hashlib.file_digest(fp, "sha256").hexdigest() == entry["sha256"]


def download(entry: dict) -> Path:
    url = entry.get("url") or (
        f"https://huggingface.co/{entry['repo']}/resolve/{entry['revision']}/{entry['filename']}"
    )
    CACHE.mkdir(parents=True, exist_ok=True)
    file = CACHE / url.rsplit("/", 1)[-1]
    if verify(file, entry):
        return file
    if file.exists():
        raise ValueError(f"{file.name} не прошёл проверку целостности, перенесите файл из кеша")
    size = entry["size"]
    chunk = 64 * 2**20
    print(f"Загрузка {file.name}, {size / 2**20:.1f} МиБ", file=sys.stderr, flush=True)

    def fetch(start: int) -> Path:
        stop = min(size, start + chunk)
        part = file.with_name(f"{file.name}.{start}.part")
        for attempt in range(4):
            pos = start + (part.stat().st_size if part.exists() else 0)
            if pos == stop:
                return part
            req = urllib.request.Request(url, headers={"Range": f"bytes={pos}-{stop - 1}"})
            try:
                with urllib.request.urlopen(req, timeout=60) as response:
                    if (
                        response.status != 206
                        or response.headers.get("Content-Range") != f"bytes {pos}-{stop - 1}/{size}"
                    ):
                        raise OSError("Сервер не подтвердил заданный диапазон")
                    with part.open("ab") as dst:
                        shutil.copyfileobj(response, dst, 1024**2)
                if part.stat().st_size == stop - start:
                    return part
                raise OSError("Неполная загрузка")
            except OSError:
                if attempt == 3:
                    raise
                time.sleep(2**attempt)
        raise OSError(file.name)

    with ThreadPoolExecutor(max_workers=int(os.getenv("NIMBUS_DOWNLOAD_WORKERS", "6"))) as pool:
        parts = list(pool.map(fetch, range(0, size, chunk)))
    tmp = file.with_suffix(file.suffix + ".tmp")
    with tmp.open("wb") as dst:
        for part in parts:
            with part.open("rb") as fp:
                shutil.copyfileobj(fp, dst, 1024**2)
            part.unlink()
    if not verify(tmp, entry):
        raise ValueError(f"Ошибка SHA-256 {file.name}")
    tmp.replace(file)
    return file


def install(cpu: bool) -> Path:
    if platform.machine().lower() not in ("amd64", "x86_64") or platform.system() not in (
        "Linux",
        "Windows",
    ):
        raise SystemExit("Автоустановка поддерживает Windows/Linux x64")
    system = "win" if os.name == "nt" else "linux"
    backend = "cpu" if cpu else "cuda"
    dest = CACHE / f"{CONFIG['build']}-{backend}"
    binary = "llama-server.exe" if os.name == "nt" else "llama-server"
    marker = dest / ".installed"
    assets = CONFIG["runtime"][f"{system}-{backend}"]
    stamp = " ".join(f["sha256"] for f in assets)
    if not marker.exists() or marker.read_text() != stamp or not any(dest.rglob(binary)):
        dest.mkdir(parents=True, exist_ok=True)
        for asset in assets:
            archive = download(asset)
            if archive.suffix == ".zip":
                with zipfile.ZipFile(archive) as zf:
                    zf.extractall(dest)
            else:
                with tarfile.open(archive, "r:gz") as tf:
                    tf.extractall(dest, filter="data")
        marker.write_text(stamp)
    return next(dest.rglob(binary))


def command(alias: str, port: int = 18080, cpu: bool = False, **overrides) -> list[str]:
    binary = install(cpu)
    weights = download(CONFIG["models"][alias])
    settings = CONFIG["profiles"]["cpu" if cpu else "gpu"] | overrides
    return [
        str(binary),
        "-m",
        str(weights),
        "--alias",
        alias,
        "--port",
        str(port),
        "--host",
        "127.0.0.1",
        "--no-webui",
        "--offline",
        "-ngl",
        str(settings["layers"]),
        "-t",
        str(settings["threads"]),
        "-fa",
        settings["flash"],
        "-ctk",
        settings["cache"],
        "-ctv",
        settings["cache"],
        "-c",
        str(settings["context"] * settings["slots"]),
        "-np",
        str(settings["slots"]),
        "-b",
        str(settings["batch"]),
        "-ub",
        str(settings["ubatch"]),
        "--cache-ram",
        "512",
        "--jinja",
        "--reasoning",
        "off",
        "--chat-template-kwargs",
        '{"enable_thinking":false}',
    ]


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["fetch", "serve", "command"])
    current = json.loads((ROOT / "conf/runtime.json").read_text(encoding="utf-8"))["model"]
    parser.add_argument("--model", default=current, choices=CONFIG["models"])
    parser.add_argument("--cpu", action="store_true", help="Установить сборку для CPU")
    parser.add_argument("--port", type=int, default=18080)
    args = parser.parse_args()
    cmd = command(args.model, args.port, args.cpu)
    if args.action == "serve":
        raise SystemExit(subprocess.call(cmd))
    if args.action == "command":
        print(json.dumps(cmd))
    else:
        print(f"Готово: llama.cpp {CONFIG['build']}, {args.model}")


if __name__ == "__main__":
    main()
