"""Пересчёт итогов и SVG из клиентских строк и выборок nvidia-smi."""

import argparse
import json
from html import escape
from pathlib import Path
from statistics import mean, median


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def summarize(path):
    stats = read(path / "summary.json")
    rows = read(path / "requests.json")
    samples = read(path / "resources.json")
    traces = [r["trace"] for r in rows if r.get("trace")]
    spans = [s for t in traces for s in t["generations"]]
    result = {
        "concurrency": stats["concurrency"],
        "seconds": stats["seconds"],
        "n": len(rows),
        "errors": stats["errors"],
        "error_rate": stats["error_rate"],
        "timeouts": stats["timeouts"],
        "rps": len(rows) / stats["seconds"],
        "samples": len(samples),
        "queue_max": max((t["queue"] for t in traces), default=None),
        "output_tokens": sum(s.get("output_tokens") or 0 for s in spans),
        "input_tokens": sum(s.get("input_tokens") or 0 for s in spans),
    }
    result["output_tps"] = result["output_tokens"] / stats["seconds"]
    success = len(rows) - stats["errors"]
    for k in ("ttft_ms", "duration_ms"):
        for p in (50, 90, 95, 99):
            result[f"{k}_p{p}"] = stats[k].get(f"p{p}")
    for key in ("vram_mib", "ram_mib", "gpu_pct", "cpu_pct", "watts", "temp_c"):
        vals = [s[key] for s in samples if s.get(key) is not None]
        if vals:
            result[key + "_max"] = max(vals)
            result[key + "_avg"] = mean(vals)
    for k, items in [
        ("queue_ms", traces),
        ("first_token_ms", spans),
        ("prompt_per_second", [s.get("timings", {}) for s in spans]),
        ("predicted_per_second", [s.get("timings", {}) for s in spans]),
    ]:
        v = [t[k] for t in items if t.get(k) is not None]
        result[k + "_median"] = median(v) if v else None
    if success:
        result["seconds_per_success"] = stats["seconds"] / success
        if "watts_avg" in result:
            result["gpu_joule_estimate_per_success"] = (
                result["watts_avg"] * result["seconds_per_success"]
            )
    return result


def chart(rows):
    panels = [
        ("ttft_ms_p50", "Первый текст · p50, мс"),
        ("duration_ms_p50", "Полный ответ · p50, мс"),
        ("rps", "Пропускная способность, запросов/с"),
        ("errors", "Ошибки, из 10"),
        ("gpu_pct_avg", "Загрузка GPU, среднее, %"),
        ("cpu_pct_avg", "Загрузка CPU, среднее, %"),
        ("vram_mib_max", "Пиковая видеопамять, МиБ"),
        ("ram_mib_max", "Занятая ОЗУ, пик, МиБ"),
    ]
    svg = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="892" viewBox="0 0 1000 892">',
        '<rect width="100%" height="100%" fill="#f3f6f9"/>',
        '<g font-family="Segoe UI,Arial,sans-serif" fill="#172f47">',
        '<text x="34" y="46" font-size="26" font-weight="bold">Нагрузка на локальный стенд</text>',
        '<text x="34" y="77" font-size="16">Слева указано число одновременных запросов. Прогрев исключён.</text>',
    ]
    for i, (key, label) in enumerate(panels):
        x = 28 + 480 * (i % 2)
        y = 105 + 194 * (i // 2)
        scale = max([float(r.get(key) or 0) for r in rows] + [1])
        if "pct" in key:
            scale = 100
        svg += [
            f'<rect x="{x}" y="{y}" width="462" height="178" rx="8" fill="white"/>',
            f'<text x="{x + 16}" y="{y + 30}" font-weight="bold" font-size="17">{escape(label)}</text>',
        ]
        for j, r in enumerate(rows):
            value = r.get(key)
            num = "-" if value is None else f"{value:.2f}".rstrip("0").rstrip(".").replace(".", ",")
            fill = ["#49769a", "#168378", "#ca732f"][j]
            y0 = y + 53 + j * 40
            svg += [
                f'<text x="{x + 18}" y="{y0 + 14}" font-size="15">{r["concurrency"]}</text>',
                f'<rect x="{x + 46}" y="{y0}" width="308" height="18" rx="3" fill="#ecf1f5"/>',
                f'<rect x="{x + 46}" y="{y0}" width="{308 * (value or 0) / scale:.1f}" height="18" rx="3" fill="{fill}"/>',
                f'<text x="{x + 443}" y="{y0 + 14}" font-size="15" text-anchor="end">{num}</text>',
            ]
    return "\n".join(svg + ["</g></svg>"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", nargs="?", type=Path, default=Path("results/load"))
    args = parser.parse_args()
    records = [summarize(args.folder / str(c)) for c in (1, 4, 8)]
    (args.folder / "metrics.json").write_text(
        json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (args.folder / "load.svg").write_text(chart(records), encoding="utf-8")
