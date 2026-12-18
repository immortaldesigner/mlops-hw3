"""Недоверенные аргументы не участвуют в выборе URL, SQL или владельца."""

import asyncio
import os
from time import perf_counter

import httpx

from . import retrieval
from .config import CFG, DOMAIN
from .contracts import TOOLS
from .model import ms
from .storage import connect


class BudgetError(Exception):
    pass


class Denied(Exception):
    pass


def lookup(query):
    with connect() as db:
        return retrieval.search(db, query, hybrid=CFG["hybrid"])


class Tools:
    def __init__(self, client, user, trace):
        self.client, self.user, self.trace = client, user, trace
        self.seen = set()

    async def call(self, name, args, *, approved=False):
        if name not in TOOLS or name == "create_ticket" and not approved:
            raise Denied()
        input_type, output_type = TOOLS[name]
        data = input_type.model_validate(args).model_dump()
        key = (name, str(data))
        if key in self.seen or len(self.seen) >= CFG["max_steps"]:
            raise BudgetError()
        self.seen.add(key)
        span = {"name": name, "args": data, "attempts": []}
        self.trace["tools"].append(span)
        start = perf_counter()
        try:
            if name == "search_knowledge":
                result = await asyncio.to_thread(lookup, data["query"])
            else:
                result = await self.remote(span, name, data)
            span["result"] = output_type.model_validate(result).model_dump()
            return span["result"]
        finally:
            span["ms"] = ms(start)

    async def remote(self, span, name, data):
        headers = {
            "X-Actor": self.user,
            "X-Service": os.environ["SERVICE_SECRET"],
            "X-Request-ID": self.trace["request_id"],
        }
        for attempt in range(CFG["attempts"]):
            start = perf_counter()
            event: dict = {"n": attempt + 1}
            span["attempts"].append(event)
            try:
                response = await self.client.post(
                    DOMAIN + "/" + name, json=data, headers=headers, timeout=CFG["http_timeout"]
                )
                event["status"] = response.status_code
                if response.status_code in {403, 404}:
                    raise Denied()
                response.raise_for_status()
                return response.json()
            except (httpx.TransportError, httpx.HTTPStatusError) as e:
                event["error"] = type(e).__name__
                if (
                    attempt + 1 == CFG["attempts"]
                    or isinstance(e, httpx.HTTPStatusError)
                    and e.response.status_code < 500
                ):
                    raise
            finally:
                event["ms"] = ms(start)
            await asyncio.sleep(0.08)
