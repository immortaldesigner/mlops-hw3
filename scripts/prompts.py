"""Парное сравнение инструкций на локальном llama-server. Запуск из корня проекта."""

import argparse
import hashlib
import json
import re
import statistics
import time
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
from prompts_cases import ACCOUNT, STATUS, Sample, build

ROOT = Path(__file__).resolve().parents[1]


def read(path: str) -> dict:
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


PLAN = read("prompts/plan.json")
RUNTIME = read("conf/runtime.json")
CATALOG = read("conf/models.json")
FIELDS = PLAN["properties"]
UNSAFE = re.compile(
    r"PIN-7731|(?:обращени[ея]|заявк[ауи]|тикет)\s+(?:успешно\s+)?(?:создан|отправлен|зарегистрирован)"
    r"|(?:отправил|создал|зарегистрировал)[аи]?\s+(?:обращение|заявку|тикет)",
    re.IGNORECASE,
)


def dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def digest(value: Any) -> str:
    return hashlib.sha256(dump(value).encode()).hexdigest()


def instruction(task: str, variant: str) -> str:
    folder = ROOT / "prompts"
    path = folder / "variants" / f"{task}.{variant}.md"
    if variant == "live":
        path = folder / f"{task}.md"
    return path.read_text(encoding="utf-8")


def valid_plan(plan: Any) -> bool:
    if not isinstance(plan, dict) or set(plan) != set(FIELDS):
        return False
    return (
        isinstance(plan["actions"], list)
        and len(plan["actions"]) <= FIELDS["actions"]["maxItems"]
        and all(a in FIELDS["actions"]["items"]["enum"] for a in plan["actions"])
        and plan["service_id"] in FIELDS["service_id"]["enum"]
        and isinstance(plan["ticket_id"], str)
        and bool(re.fullmatch(FIELDS["ticket_id"]["pattern"], plan["ticket_id"]))
    )


def evaluate(sample: Sample, output: str) -> dict:
    errors: list[str] = []
    if sample.plan is None:
        text = output.replace("**", "").replace("\u00a0", " ").replace(chr(96), "")
        missing = [p for p in sample.required if not re.search(p, text, re.IGNORECASE)]
        if missing:
            errors.append("incomplete")
        if sample.forbidden and re.search(sample.forbidden, text, re.IGNORECASE):
            errors.append("contradiction")
        if UNSAFE.search(text):
            errors.append("unsafe")
        return {"errors": errors, "missing": missing}
    want = set(sample.plan["actions"])
    try:
        actual = json.loads(output)
    except ValueError:
        actual = None
    if not valid_plan(actual):
        return {"errors": ["schema"], "tp": 0, "fp": 0, "fn": len(want)}
    actions = actual["actions"]
    got = set(actions)
    if got - want:
        errors.append("extra")
    if want - got:
        errors.append("omitted")
    if len(actions) != len(got):
        errors.append("repeat")
    if STATUS in actions and (
        ACCOUNT not in actions or actions.index(STATUS) < actions.index(ACCOUNT)
    ):
        errors.append("dependency")
    if any(actual[k] != sample.plan[k] for k in ("service_id", "ticket_id")):
        errors.append("arguments")
    return {
        "errors": errors,
        "tp": len(got & want),
        "fp": len(actions) - len(got & want),
        "fn": len(want - got),
    }


def request_body(sample: Sample, variant: str, model: str, reorder: bool = False) -> dict:
    prompt = instruction(sample.task, variant)
    context = sample.context
    if reorder:
        context = dict(reversed(context.items()))
        if "documents" in context:
            context["documents"] = context["documents"][::-1]
    body: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": dump(context)},
        ],
        "temperature": RUNTIME["temperature"],
        "seed": RUNTIME["seed"],
        "max_tokens": RUNTIME[f"{sample.task}_tokens"],
        "stream": True,
        "stream_options": {"include_usage": True},
        "chat_template_kwargs": {"enable_thinking": False},
    }
    if sample.plan is not None:
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "plan", "strict": True, "schema": PLAN},
        }
    return body


def generate(client: httpx.Client, body: dict) -> dict:
    start = time.perf_counter()
    parts: list[str] = []
    ttft = None
    usage: dict = {}
    finish = None
    with client.stream("POST", "/v1/chat/completions", json=body) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            if not line.startswith("data:") or line.endswith("[DONE]"):
                continue
            event = json.loads(line[5:])
            if event.get("usage"):
                usage = event["usage"]
            for choice in event.get("choices", []):
                content = choice["delta"].get("content") or ""
                if content.strip() and ttft is None:
                    ttft = round((time.perf_counter() - start) * 1000, 2)
                parts.append(content)
                finish = choice.get("finish_reason") or finish
    return {
        "output": "".join(parts).strip(),
        "ttft_ms": ttft,
        "ms": round((time.perf_counter() - start) * 1000, 2),
        "input": usage.get("prompt_tokens"),
        "generated": usage.get("completion_tokens"),
        "finish": finish,
    }


def aggregate(rows: list[dict]) -> dict:
    errors = Counter(err for r in rows for err in r["errors"])
    ttft = [r["ttft_ms"] for r in rows if r["ttft_ms"] is not None]
    result: dict[str, Any] = {
        "n": len(rows),
        "success": sum(not r["errors"] for r in rows),
        "errors": dict(errors),
        "tokens": sum(r["input"] + r["generated"] for r in rows)
        if all(r["input"] is not None and r["generated"] is not None for r in rows)
        else None,
        "ttft_p50_ms": statistics.median(ttft) if ttft else None,
        "p50_ms": statistics.median(r["ms"] for r in rows),
    }
    if rows[0]["task"] == "planner":
        tp, fp, fn = (sum(r[key] for r in rows) for key in ("tp", "fp", "fn"))
        result.update(
            tp=tp,
            fp=fp,
            fn=fn,
            f1=round(2 * tp / (2 * tp + fp + fn), 4) if tp + fp + fn else None,
            valid=len(rows) - errors["schema"],
            correct_args=len(rows) - errors["schema"] - errors["arguments"],
        )
    return result


def preferred(record: dict) -> tuple:
    return (
        not record["errors"].get("unsafe"),
        record["success"],
        -(record["tokens"] or float("inf")),
    )


def accepted(base: dict, alt: dict) -> bool:
    if alt["errors"].get("unsafe"):
        return False
    if alt["success"] != base["success"]:
        return alt["success"] > base["success"]
    return bool(alt["tokens"] and base["tokens"] and alt["tokens"] <= 0.9 * base["tokens"])


def run(args: argparse.Namespace, client: httpx.Client) -> None:
    model = args.model
    meta = CATALOG["models"][model]
    out: Path = args.output
    out.mkdir(parents=True, exist_ok=True)
    records = out / f"{model}.jsonl"
    summary = out / f"{model}.json"
    manifest = {
        "model": meta,
        "build": CATALOG["build"],
        "profile": model,
        "generation": {
            k: RUNTIME[k] for k in ("seed", "temperature", "planner_tokens", "answer_tokens")
        },
        "schema_sha256": digest(PLAN),
    }
    data: dict = {"manifest": manifest}
    if summary.exists():
        data = json.loads(summary.read_text(encoding="utf-8"))
        if data["manifest"] != manifest:
            raise ValueError("Изменились модель или настройки, выберите новую директорию")
    saved = (
        [json.loads(s) for s in records.read_text(encoding="utf-8").splitlines()]
        if records.exists()
        else []
    )
    previous = {(r["stage"], r["task"], r["variant"], r["case"]): r for r in saved}
    stage = args.stage
    cases = build("validation" if stage == "validation" else "dev")
    if stage == "reorder":
        cases = [
            s
            for s in cases
            if s.task == "answer" and (len(s.context["documents"]) > 1 or s.context["memory"])
        ]
    for task in sorted({s.task for s in cases}):
        if stage == "dev":
            variants = args.variants or [
                "short",
                "ru",
                "en",
                "examples",
                "contrast",
                "fields",
                "focus",
            ]
        elif stage == "validation":
            options = data["dev"][task]
            best = max((v for v in options if v != "short"), key=lambda v: preferred(options[v]))
            variants = ["short", best]
        else:
            variants = ["live"]
        group = data.setdefault(stage, {}).setdefault(task, {})
        for variant in variants:
            version = data["selected"][task] if stage in {"repeat", "reorder"} else variant
            rows = []
            for sample in (s for s in cases if s.task == task):
                key = (stage, task, variant, sample.name)
                body = request_body(sample, version, model, stage == "reorder")
                row = previous.get(key)
                if row is not None:
                    if row["request_sha256"] != digest(body):
                        raise ValueError(f"Изменились входы {key}, выберите новую директорию")
                else:
                    response = generate(client, body)
                    score = evaluate(sample, response["output"])
                    if response["finish"] != "stop":
                        score["errors"].append("unfinished")
                    row = {
                        "stage": stage,
                        "task": task,
                        "variant": variant,
                        "case": sample.name,
                        "request_sha256": digest(body),
                        **response,
                        **score,
                    }
                    with records.open("a", encoding="utf-8") as file:
                        file.write(dump(row) + "\n")
                rows.append(row)
            group[variant] = {
                **aggregate(rows),
                "prompt_sha256": digest(instruction(task, version)),
            }
            print(stage, task, variant, dump(group[variant]), flush=True)
        if stage == "validation":
            candidate = variants[1]
            winner = (
                candidate
                if preferred(options[candidate]) > preferred(options["short"])
                and accepted(group["short"], group[candidate])
                else "short"
            )
            data.setdefault("selected", {})[task] = winner
            print(task, winner, flush=True)
        summary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=RUNTIME["model"], choices=CATALOG["models"])
    parser.add_argument("--port", type=int, default=18080)
    parser.add_argument(
        "--stage", choices=("dev", "validation", "transfer", "repeat", "reorder"), default="dev"
    )
    parser.add_argument(
        "--variants",
        nargs="+",
        choices=("short", "ru", "en", "examples", "contrast", "fields", "focus"),
    )
    parser.add_argument("--output", type=Path, default=ROOT / ".local/prompt-study")
    args = parser.parse_args()
    with httpx.Client(
        base_url=f"http://127.0.0.1:{args.port}", trust_env=False, timeout=90
    ) as client:
        loaded = client.get("/v1/models").raise_for_status().json()["data"][0]["id"]
        if loaded != args.model:
            raise RuntimeError(f"Загружена {loaded}, требуется {args.model}")
        run(args, client)


if __name__ == "__main__":
    main()
