"""OpenAI-совместимый локальный поток. Токены планировщика не отправляем клиенту."""

import asyncio
import json
from time import perf_counter

import httpx

from .config import CFG, FAKE, LLM, ROOT, read
from .contracts import Plan


def ms(start):
    return round((perf_counter() - start) * 1000, 3)


async def generate(client: httpx.AsyncClient, phase: str, data: dict, trace: dict):
    start = perf_counter()
    span = {"phase": phase, "first_token_ms": None}
    trace["generations"].append(span)
    messages = [
        {
            "role": "system",
            "content": (ROOT / "prompts" / f"{phase}.md").read_text(encoding="utf8"),
        },
        {"role": "user", "content": json.dumps(data, ensure_ascii=False)},
    ]
    if len(messages[1]["content"]) > 6800:
        raise ValueError("input budget")
    params = {
        "model": CFG["model"],
        "messages": messages,
        "temperature": CFG["temperature"],
        "seed": CFG["seed"],
        "max_tokens": CFG[phase + "_tokens"],
        "stream": True,
        "stream_options": {"include_usage": True},
        "chat_template_kwargs": {"enable_thinking": False},
    }
    if phase == "planner":
        params["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "plan", "strict": True, "schema": read("prompts/plan.json")},
        }
    try:
        if FAKE:
            from tests.simulator import simulate

            async for chunk in simulate(phase, data):
                yield chunk
            return
        async with client.stream(
            "POST", LLM + "/v1/chat/completions", json=params, timeout=CFG["timeout"]
        ) as response:
            response.raise_for_status()
            has_content = False
            async for line in response.aiter_lines():
                if line.startswith("event:") and line[6:].strip() == "error":
                    raise httpx.RemoteProtocolError("model error event")
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if raw == "[DONE]":
                    if not has_content:
                        raise ValueError("empty model output")
                    return
                event = json.loads(raw)
                if not isinstance(event, dict) or event.get("error") is not None:
                    raise httpx.RemoteProtocolError("model stream error")
                if event.get("usage"):
                    span["input_tokens"] = event["usage"].get("prompt_tokens")
                    span["output_tokens"] = event["usage"].get("completion_tokens")
                if event.get("timings"):
                    span["timings"] = event["timings"]
                for choice in event.get("choices", []):
                    if choice.get("finish_reason") == "length":
                        raise ValueError("token budget")
                    if choice.get("finish_reason") not in {None, "stop"}:
                        raise ValueError("unsuccessful finish")
                    token = choice.get("delta", {}).get("content")
                    if token:
                        has_content = has_content or bool(token.strip())
                        if span["first_token_ms"] is None:
                            span["first_token_ms"] = ms(start)
                        yield token
        raise ValueError("incomplete stream")
    finally:
        span["duration_ms"] = ms(start)


async def plan(client, question, history, trace):
    for attempt in range(CFG["attempts"]):
        try:
            raw = "".join(
                [
                    s
                    async for s in generate(
                        client, "planner", {"question": question, "history": history}, trace
                    )
                ]
            )
            return Plan.model_validate_json(raw)
        except (ValueError, httpx.TransportError) as e:
            trace["errors"].append(
                {"stage": "plan", "error": type(e).__name__, "attempt": attempt + 1}
            )
            if attempt + 1 == CFG["attempts"]:
                raise
            await asyncio.sleep(0.1)
