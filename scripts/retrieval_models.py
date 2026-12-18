"""Загрузка закреплённых ONNX и tokenizer.json из Hugging Face."""

import argparse
import hashlib
import json
import os
from pathlib import Path
from time import sleep

import requests

ROOT = Path(__file__).resolve().parents[1]
CACHE = Path(os.environ.get("NIMBUS_RAG_DIR", ROOT / ".models/rag"))


def fetch(url: str, target: Path, sha: str) -> None:
    if target.exists():
        with target.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() == sha:
                return
    target.parent.mkdir(exist_ok=True, parents=True)
    part = target.with_suffix(".part")
    for attempt in range(3):
        try:
            digest = hashlib.sha256()
            with requests.get(url, stream=True, timeout=(20, 120)) as response:
                response.raise_for_status()
                with part.open("wb") as stream:
                    for chunk in response.iter_content(1 << 20):
                        digest.update(chunk)
                        stream.write(chunk)
            if digest.hexdigest() != sha:
                raise ValueError(f"Контрольная сумма {target.name} не совпадает")
            part.replace(target)
            return
        except (requests.RequestException, ValueError):
            if attempt == 2:
                raise RuntimeError(f"Ошибка загрузки или проверки {url}") from None
            sleep(2**attempt)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true", help="включая модели сравнения")
    args = parser.parse_args()
    models = json.loads((ROOT / "conf/retrieval_models.json").read_text(encoding="utf-8"))
    model = json.loads((ROOT / "conf/retrieval.json").read_text(encoding="utf-8"))["model"]
    for alias in models if args.all else [model]:
        item = models[alias]
        print(f"{item['repo']} @ {item['revision']}", flush=True)
        for name, sha in item["files"].items():
            url = f"https://huggingface.co/{item['repo']}/resolve/{item['revision']}/{name}"
            fetch(url, CACHE / alias / Path(name).name, sha)


if __name__ == "__main__":
    main()
