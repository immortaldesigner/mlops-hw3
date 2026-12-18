"""Сводка и фронт Парето по сохранённым измерениям, без повторного запуска модели."""

import argparse
import hashlib
import json
import sys
from html import escape
from pathlib import Path
from statistics import mean, median
from typing import Any

BASE = Path(__file__).resolve().parents[1] / "results/benchmarks"


def outputs_hash(data: dict) -> str:
    rows = data["rows"] + data["parallel"]
    items = [(r["id"], r.get("text"), r["pass"]) for r in rows]
    return hashlib.sha256(json.dumps(items).encode()).hexdigest()


def summarize(file: Path, notes: dict) -> dict[str, Any]:
    data = json.loads(file.read_text(encoding="utf-8"))
    samples = data["samples"]
    rows = data["rows"]
    executed = [row for row in rows if "skipped" not in row]
    routes = [r for r in rows if "valid" in r]
    observed = [r["timings"] for r in executed if "timings" in r]
    verdict = notes.get(file.stem, {})
    reviewed = verdict.get("sha256") == outputs_hash(data)

    def successes(field: str) -> int:
        changes = verdict.get(field, {})
        flags = {s["id"]: s["pass"] for s in data[field]}
        if reviewed:
            for key, reason in changes.items():
                if not reason:
                    raise ValueError(f"{file.name}: {key} без объяснения")
                flags[key] = not flags[key]
        return sum(flags.values())

    def rate(phase: str) -> float:
        tokens = sum(t[phase + "_n"] for t in observed)
        return tokens * 1000 / max(0.001, sum(t[phase + "_ms"] for t in observed))

    def avg(field: str) -> float:
        values = [s[field] for s in samples if field in s]
        return mean(values) if values else float("nan")

    def peak(field: str) -> float:
        return max((s[field] for s in samples if field in s), default=float("nan"))

    return {
        "name": file.stem,
        "reviewed": reviewed,
        "phase": data["stage"],
        "n": len(rows),
        "auto": data["passed"],
        "ok": successes("rows"),
        "json": sum(r["valid"] for r in routes),
        "tools": sum(r["tool"] for r in routes),
        "route": sum(r["pass"] for r in routes),
        "routes": len(routes),
        "ok4": successes("parallel"),
        "errors": data["errors"],
        "mib": peak("memory.used"),
        "rss": peak("server_mib"),
        "gpu": avg("utilization.gpu"),
        "cpu": avg("cpu"),
        "ram": avg("ram_mib"),
        "power": avg("power.draw"),
        "temp": peak("temperature.gpu"),
        "load": data["load_s"],
        "ptps": rate("prompt"),
        "tps": rate("predicted"),
        "rps": len(executed) / data["serial_s"],
        "ttft": (data["median_ttft_s"] or float("nan")) * 1000,
        "elapsed": (data["median_elapsed_s"] or float("nan")) * 1000,
        "qps4": 4 / data["parallel_s"],
        "first_text": median(
            [r["ttft_s"] for r in executed if "valid" not in r and r["ttft_s"] is not None]
            or [float("nan")]
        )
        * 1000,
    }


def dominates(x: dict, y: dict) -> bool:
    def objectives(row: dict) -> tuple:
        return (row["ok"], row["ok4"], -row["elapsed"], -row["mib"], -row["rss"])

    if x["phase"] != y["phase"] or not (x["reviewed"] and y["reviewed"]):
        return False
    a, b = objectives(x), objectives(y)
    return a != b and all(i >= j for i, j in zip(a, b))


def render(rows: list[dict]) -> str:
    report = [
        "Модель, этап, профиль | JSON | Действие | С арг. | Авто | Разбор | Паралл. | Ошибок | Парето",
        "---|---:|---:|---:|---:|---:|---:|---:|---",
    ]
    for row in rows:
        frontier = "да" if not any(dominates(x, row) for x in rows) else "нет"
        if not row["reviewed"]:
            frontier = "?"
        report.append(
            (
                "{name}|{json}/{routes}|{tools}|{route}|{auto}/{n}|{ok}/{n}|{ok4}/4|{errors}|"
                + frontier
            ).format(**row)
        )
    report.extend(
        [
            "",
            "Модель, этап, профиль | Загрузка, с | Первый текст, мс | E2E, мс | Вход, ток/с | Выход, ток/с | Запр/с | 4 запр/с",
            "---|---:|---:|---:|---:|---:|---:|---:",
        ]
    )
    for row in rows:
        report.append(
            "{name}|{load:.2f}|{first_text:.0f}|{elapsed:.0f}|{ptps:.0f}|{tps:.0f}|{rps:.2f}|{qps4:.2f}".format(
                **row
            )
        )
    report.extend(
        [
            "",
            "Модель, этап, профиль | VRAM, МиБ | RSS, МиБ | RAM, МиБ | GPU, % | CPU, % | Вт | °C",
            "---|---:|---:|---:|---:|---:|---:|---:",
        ]
    )
    for row in rows:
        report.append(
            "{name}|{mib:.0f}|{rss:.0f}|{ram:.0f}|{gpu:.1f}|{cpu:.1f}|{power:.1f}|{temp:.0f}".format(
                **row
            )
        )
    return "\n".join(report)


def chart(rows: list[dict], path: Path) -> None:
    subset = sorted(
        (r for r in rows if r["phase"] == "A" and r["reviewed"]),
        key=lambda r: (-r["ok"], r["elapsed"]),
    )
    if not subset:
        raise SystemExit("Для графика необходимы результаты смысловой проверки этапа A")
    height = 146 + len(subset) * 41
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="1040" height="{height}" viewBox="0 0 1040 {height}">',
        "<title>Скрининг локальных генераторов, этап A</title>",
        '<rect width="100%" height="100%" fill="#fafbfd"/>',
        '<g font-family="Segoe UI, sans-serif" fill="#192d47" font-size="15">',
        '<text x="26" y="37" font-size="23" font-weight="600">Проверки на русском языке, этап A</text>',
        '<text x="26" y="64">После смысловой сверки. Все шкалы от нуля, время и память указаны для одного запуска.</text>',
        '<text x="26" y="102" font-weight="600">Модель и профиль</text>',
    ]
    columns = [
        ("ok", "Успехи из 15", 15, "#19745d"),
        ("elapsed", "E2E, мс", max(r["elapsed"] for r in subset), "#3866a5"),
        ("mib", "VRAM, МиБ", 8192, "#78589b"),
    ]
    for j, (key, label, maximum, color) in enumerate(columns):
        x = 272 + j * 250
        svg.append(f'<text x="{x}" y="102" font-weight="600">{label}</text>')
        for i, row in enumerate(subset):
            y = 121 + i * 41
            if j == 0:
                name = escape(row["name"].replace("-A-", " · "))
                svg.append(f'<text x="26" y="{y + 14}">{name}</text>')
            width = row[key] * 173 / maximum
            svg.extend(
                [
                    f'<rect x="{x}" y="{y}" width="173" height="17" rx="3" fill="#e1e6ed"/>',
                    f'<rect x="{x}" y="{y}" width="{width:.1f}" height="17" rx="3" fill="{color}"/>',
                    f'<text x="{x + 185}" y="{y + 14}">{row[key]:.0f}</text>',
                ]
            )
    path.write_text("\n".join(svg + ["</g></svg>"]), encoding="utf-8")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=BASE / "models")
    parser.add_argument("--notes", type=Path, default=BASE / "models-review.json")
    parser.add_argument("--chart", type=Path, help="Сохранить график этапа A в SVG")
    args = parser.parse_args()
    notes = json.loads(args.notes.read_text(encoding="utf-8")) if args.notes.exists() else {}
    rows = [summarize(path, notes) for path in sorted(args.out.glob("*.json"))]
    if not rows:
        raise SystemExit("Нет измерений")
    if any(not r["reviewed"] for r in rows):
        print(
            "Для строк «?» нет сверки именно этих ответов. Приведены только автоматические оценки."
        )
    if args.chart:
        chart(rows, args.chart)
    print(render(rows))


if __name__ == "__main__":
    main()
