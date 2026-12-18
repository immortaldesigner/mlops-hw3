"""Только для изолированных контрактных тестов, без сетевой модели."""

import asyncio
import re

from nimbus.contracts import Plan


async def simulate(phase, data):
    q = data["question"].lower()
    if phase == "planner":
        ids = re.findall(r"\bt\d+\b", q)
        if "timeout" in q:
            raise TimeoutError()
        if "malformed" in q:
            yield "{"
            return
        if "loop" in q:
            actions = ["get_account"] * 2
        elif ids:
            actions = ["get_ticket"]
        elif "обращен" in q or "измени" in q:
            actions = ["propose_ticket"]
        elif "сбой" in q:
            actions = ["get_account", "get_service_status"]
        elif "тариф" in q:
            actions = ["get_account"]
        elif "помн" in q:
            actions = ["recall_memory"]
        else:
            actions = ["search_knowledge"]
        yield Plan.model_validate(
            {"actions": actions, "service_id": "upload", "ticket_id": ids[0].upper() if ids else ""}
        ).model_dump_json()
    else:
        if "slow" in q:
            await asyncio.sleep(4)
        yield "Ответ "
        await asyncio.sleep(0.04)
        yield "по данным сервиса. "
        for fact in data["memory"]:
            yield fact["value"]
