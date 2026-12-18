"""Сборка одного из измеренных снимков в отдельной директории."""

import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


PUNCTUATION = read("tools/punctuation.json")


def original_bytes(name):
    """По пути из комплекта возвращает байты до замены тире и проверяет исходный SHA-256."""
    path = (ROOT / name).resolve()
    if not path.is_relative_to(ROOT):
        raise ValueError(name)
    data = path.read_bytes()
    item = PUNCTUATION.get(name)
    if not item:
        return data
    text = data.decode("utf-8")
    parts = []
    cursor = 0
    for start, current, previous in item["restore"]:
        if start < cursor or not text.startswith(current, start):
            raise ValueError(f"Файл изменён: {name}")
        parts.extend((text[cursor:start], previous))
        cursor = start + len(current)
    parts.append(text[cursor:])
    data = "".join(parts).encode("utf-8")
    if hashlib.sha256(data).hexdigest() != item["sha256"]:
        raise ValueError(f"Контрольная сумма исходного файла не совпала: {name}")
    return data


def recorded_manifest(meta):
    """Восстанавливает из опубликованного манифеста точный файл запуска Windows."""
    original = meta.copy()
    publication = original.pop("publication")
    original["files"] = meta["files"] | publication["original_files"]
    text = json.dumps(original, ensure_ascii=False, indent=2).replace("\n", "\r\n")
    data = text.encode("utf-8")
    if hashlib.sha256(data).hexdigest() != publication["original_sha256"]:
        raise ValueError("Исходный манифест изменён")
    return data


def export_records(out):
    """Восстанавливает условие, входные данные и исходные записи в новом каталоге."""
    items = [ROOT / "ASSIGNMENT.md", *(ROOT / "data").glob("*"), *(ROOT / "results").rglob("*")]
    for path in items:
        if not path.is_file():
            continue
        name = path.relative_to(ROOT).as_posix()
        data = original_bytes(name)
        if path.parent == ROOT / "results" and path.suffix == ".json":
            data = recorded_manifest(json.loads(data))
        target = out / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as file:
            file.write(data)
    print("Восстановлены исходные материалы и записи измерений")


def restore(data, blocks):
    lines = data.decode("utf8").splitlines(keepends=True)
    for block in reversed(blocks):
        lines[block["start"] : block["end"]] = block["was"]
    return "".join(lines).encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--version",
        choices=["protocol", "verified", "probe", "current", "release", "recorded"],
        default="protocol",
    )
    version = parser.parse_args().version
    original = version == "protocol"
    manifest = read("results/freeze.json" if original else "results/verified.json")
    out = ROOT / ".local" / version
    if out.exists():
        raise SystemExit("Каталог уже существует. Проверьте его через scripts.freeze.")
    if version == "recorded":
        export_records(out)
        return
    release = read("tools/release.json")
    previous = read("tools/current.json") if version != "release" else {}
    if version in ("release", "current"):
        changes = {}
        manifest = read(f"results/{version}.json")
    elif version == "probe":
        snapshot = read("tools/probe.json")
        changes = snapshot["changes"]
        manifest = {"files": read("results/current.json")["files"]}
        manifest["files"].update(snapshot["files"])
    else:
        changes = read("tools/verified.json")
    sources = {}
    for name, expected in manifest["files"].items():
        source = (ROOT / name).resolve()
        target = (out / name).resolve()
        if not source.is_relative_to(ROOT) or not target.is_relative_to(out):
            raise ValueError(name)
        data = original_bytes(name)
        if name in release:
            data = restore(data, release[name])
        if name in previous:
            data = restore(data, previous[name])
        if name in changes:
            data = restore(data, changes[name])
        if original and name == "nimbus/engine.py":
            data = restore(data, read("tools/protocol.json"))
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f"Контрольная сумма не совпала для {name}")
        sources[target] = data
    for target, data in sources.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    if version == "probe":
        (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print("Собраны и проверены файлы опыта", version, len(sources))


if __name__ == "__main__":
    main()
