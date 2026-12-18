"""Сокращённый экспорт исходных dev-измерений с фильтрацией технического шума."""

import argparse
import json
from pathlib import Path


def collect(folder: Path) -> dict:
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf8"))
    rows = []
    for path in sorted(folder.glob("dev-*.json")):
        data = json.loads(path.read_text(encoding="utf8"))
        record = {
            "id": data["case"],
            "steps": [],
            "db": data["after"],
            "peak_vram_mib": max((s.get("vram_mib", 0) for s in data["resources"]), default=None),
            "seconds": data["seconds"],
        }
        for step in data["steps"]:
            if "trace" not in step:
                record["steps"].append(step)
                continue
            trace = step["trace"]
            op = {k: v for k, v in step.items() if k not in {"trace", "response"}}
            op.update({k: v for k, v in step["response"].items() if k != "events"})
            op.update(
                {
                    k: v
                    for k, v in trace.items()
                    if k
                    in {
                        "actions",
                        "plan",
                        "ticket_id",
                        "sources",
                        "errors",
                        "memory",
                        "generations",
                    }
                }
            )
            op["tools"] = [
                {
                    "name": call["name"],
                    "args": call["args"],
                    "attempts": call["attempts"],
                    "result": {k: v for k, v in call.get("result", {}).items() if k != "ranked"},
                }
                for call in trace["tools"]
            ]
            record["steps"].append(op)
        rows.append(record)
    return {"manifest": manifest, "records": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("out", type=Path)
    a = parser.parse_args()
    with a.out.open("x", encoding="utf8") as file:
        json.dump(collect(a.folder), file, ensure_ascii=False, indent=2)
