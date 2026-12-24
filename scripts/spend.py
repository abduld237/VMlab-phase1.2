"""A model client that writes down what every call costs, and stops at a limit.

Building the multimodal index and testing it run on the client's OpenAI key. Every
call is added to one file on disk as soon as it returns, from whichever script made
it, and no new call starts once the total reaches the limit agreed for this work.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "api"))

from vmlab.models.openrouter import Completion, OpenRouterClient  # noqa: E402

LEDGER = ROOT / "data" / "multimodal" / "ledger.jsonl"
LIMIT_USD = 43.25  # $40.25 spent in rounds one to five, then $3 for the after-image


# Models with OpenAI's half-price "flex" tier: slower, for work nobody waits on.
FLEX_MODELS = {"openai:gpt-6.1-terra", "openai:gpt-6-luna"}


LATER_RATE = 0.7  # what the two-hour background queue costs of the normal price


def _as_input(message: dict) -> dict:
    """A chat message in the form the Responses API takes."""
    content = message["content"]
    if isinstance(content, str):
        return message
    return {"role": message["role"], "content": [
        {"type": "input_text", "text": part["text"]} if part["type"] == "text"
        else {"type": "input_image", "image_url": part["image_url"]["url"]}
        for part in content
    ]}


class SpendingLimitReached(RuntimeError):
    """Raised before a call, never after one: nothing paid for is lost."""


def spent() -> float:
    if not LEDGER.exists():
        return 0.0
    return sum(json.loads(line)["cost"] for line in LEDGER.read_text().splitlines() if line)


def by_purpose() -> dict[str, float]:
    totals: dict[str, float] = {}
    for line in LEDGER.read_text().splitlines():
        row = json.loads(line)
        totals[row["purpose"]] = totals.get(row["purpose"], 0.0) + row["cost"]
    return dict(sorted(totals.items(), key=lambda pair: -pair[1]))


def record(purpose: str, model: str, cost: float, **details) -> None:
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    row = {"ts": time.time(), "purpose": purpose, "model": model, "cost": round(cost, 6), **details}
    with LEDGER.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        handle.write(json.dumps(row) + "\n")


def guard() -> None:
    total = spent()
    if total >= LIMIT_USD:
        raise SpendingLimitReached(f"spent ${total:.2f} of the ${LIMIT_USD:.2f} limit")


class MeteredClient(OpenRouterClient):
    """OpenRouterClient with the meter running. `purpose` names the test or build step."""

    def __init__(self, purpose: str, *, flex: bool = False, **kwargs):
        super().__init__(**kwargs)
        self.purpose = purpose
        self.flex = flex

    async def _post_with_retry(self, http, model, payload, timeout=None):
        if self.flex and model in FLEX_MODELS:
            response = await http.post(
                "/chat/completions", json={**payload, "service_tier": "flex"}, timeout=timeout or 300
            )
            if response.status_code < 400:
                return response
            # Usually 429: no flex capacity just now. Nothing was charged, and waiting
            # for it can take five minutes, so pay the normal rate instead.
        return await super()._post_with_retry(http, model, payload, timeout)

    async def complete(self, **kwargs) -> Completion:
        guard()
        answer = await super().complete(**kwargs)
        if answer.raw.get("service_tier") == "flex":
            answer.cost_usd *= 0.5
        record(
            self.purpose, kwargs["model"], answer.cost_usd, step=kwargs.get("schema_name", ""),
            prompt=answer.prompt_tokens, cached=answer.cached_tokens,
            written=answer.cache_write_tokens, completion=answer.completion_tokens,
        )
        return answer

    async def complete_later(
        self, ticket: Path, *, model: str, messages: list[dict], json_schema: dict, schema_name: str,
        max_tokens: int, effort: str = "low", every: float = 15.0, give_up: float = 7200.0,
    ) -> str:
        """The answer's text, from OpenAI's two-hour background queue at 30% off.

        For judging, which nobody waits on. The request's id is kept in `ticket` until the
        answer is in, so a run that was stopped picks up what it already sent and paid for.
        """
        if ticket.exists():
            answer_id = json.loads(ticket.read_text())["id"]
        else:
            guard()
            response = await self.openai.post("/responses", json={
                "model": model.removeprefix("openai:"),
                "background": True,
                "background_options": {"completion_window": "2h"},
                "service_tier": "default",
                "reasoning": {"effort": effort},
                "max_output_tokens": max_tokens,
                "input": [_as_input(message) for message in messages],
                "text": {"format": {
                    "type": "json_schema", "name": schema_name, "strict": True, "schema": json_schema,
                }},
            })
            if response.status_code >= 400:
                raise RuntimeError(f"{model} returned {response.status_code}: {response.text[:300]}")
            answer_id = response.json()["id"]
            ticket.parent.mkdir(parents=True, exist_ok=True)
            ticket.write_text(json.dumps({"id": answer_id, "sent": time.time()}))
        waited = 0.0
        while True:
            try:
                response = await self.openai.get(f"/responses/{answer_id}")
                body = response.json() if response.status_code < 400 else {}
            except httpx.HTTPError:
                body = {}
            if body.get("status") not in (None, "queued", "in_progress"):
                break
            if waited >= give_up:
                raise TimeoutError(f"{ticket.name} is still queued after {waited / 60:.0f} minutes")
            await asyncio.sleep(every)
            waited += every
        usage = body.get("usage") or {}
        details = usage.get("input_tokens_details") or {}
        cost = LATER_RATE * self._openai_cost({
            "prompt_tokens": usage.get("input_tokens", 0),
            "completion_tokens": usage.get("output_tokens", 0),
            "prompt_tokens_details": details,
        }, model)
        record(
            self.purpose, model, cost, step=schema_name, later=True, prompt=usage.get("input_tokens", 0),
            cached=details.get("cached_tokens") or 0, written=details.get("cache_write_tokens") or 0,
            completion=usage.get("output_tokens", 0),
        )
        ticket.unlink()
        if body["status"] != "completed":
            raise RuntimeError(f"{ticket.name}: {body['status']} {str(body.get('error') or '')[:200]}")
        return "".join(
            part.get("text") or "" for item in body.get("output") or []
            for part in item.get("content") or [] if part.get("type") == "output_text"
        )

    async def generate_image(self, **kwargs):
        guard()
        data, mime, answer = await super().generate_image(**kwargs)
        usage = answer.raw.get("usage") or {}
        record(
            self.purpose, kwargs["model"], answer.cost_usd, step="image", prompt=answer.prompt_tokens,
            image=(usage.get("input_tokens_details") or {}).get("image_tokens", 0),
            completion=answer.completion_tokens, size=kwargs.get("size") or "auto",
        )
        return data, mime, answer

    async def embed(self, texts, *, model=None):
        guard()
        return await super().embed(texts, model=model)

    def _count_embedding(self, model, tokens, cost_usd):
        super()._count_embedding(model, tokens, cost_usd)
        record(self.purpose, model, cost_usd, step="embed", prompt=tokens)


if __name__ == "__main__":
    for purpose, cost in by_purpose().items():
        print(f"{purpose:28} ${cost:8.4f}")
    print(f"{'total':28} ${spent():8.4f} of ${LIMIT_USD:.2f}")
