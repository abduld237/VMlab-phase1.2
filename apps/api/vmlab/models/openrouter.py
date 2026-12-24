"""OpenRouter client: the single gateway for vision, reasoning and embeddings.

Keeping all three behind one client is what makes the promise in the technical
approach document (§3) true in practice -- swapping a model is a config change,
not a code change, because nothing above this module knows which provider is
actually serving a request.

Costs are read back from OpenRouter's usage accounting rather than estimated
locally, so the per-analysis figure reported to the client is measured.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from dataclasses import dataclass, field
from typing import Any

import httpx

from vmlab.config import Settings, get_settings

logger = logging.getLogger(__name__)


MAX_RETRY_WAIT = 20.0


class OpenRouterError(RuntimeError):
    """A request to OpenRouter failed in a way the caller cannot retry blindly."""


# A model id with this prefix is served by OpenAI directly rather than through
# OpenRouter -- see config.openai_api_key.
OPENAI_PREFIX = "openai:"


def is_openai(model: str) -> bool:
    return model.startswith(OPENAI_PREFIX)


def _openai_id(model: str) -> str:
    return model[len(OPENAI_PREFIX):]


def _openai_effort(reasoning: dict[str, Any] | None) -> str | None:
    """OpenRouter's reasoning parameter in OpenAI's terms.

    gpt-6.2-sol accepts low, medium, high and xhigh and rejects "none", so a
    request to switch thinking off becomes the lowest effort it accepts.
    """
    if not reasoning:
        return None
    if reasoning.get("enabled") is False:
        return "low"
    return reasoning.get("effort")


# USD per million tokens: input, cached input, storing a prompt for reuse, output.
# Standard tier, short context, from developers.openai.com/api/docs/pricing on
# 2026-12-19. The main model's prices stay in Settings; these are the smaller and
# larger models that some steps use. "Storing" is the 30-minute cache write: from
# GPT-5.6 on it is charged at 1.25 times the input rate, and left out it made a
# review look up to $0.013 cheaper than it was.
OPENAI_PRICES: dict[str, tuple[float, float, float, float]] = {
    "gpt-6.3-astra": (8.00, 0.40, 10.00, 40.00),
    "gpt-6.1-terra": (1.00, 0.05, 1.25, 5.00),
    "gpt-6-luna": (0.10, 0.01, 0.125, 0.50),
}
OPENAI_EMBEDDING_PRICES = {"text-embedding-3-large": 0.13, "text-embedding-3-small": 0.02}


def cache_breakpoint() -> dict[str, Any]:
    """Mark the end of a prompt's shared part on an OpenAI content block.

    Everything up to and including the marked block is stored once and read back
    at a twentieth of the price by the next call that starts the same way. The
    answer format counts as part of the start: two calls with different JSON
    schemas share nothing (measured 2026-12-19).
    """
    return {"prompt_cache_breakpoint": {"mode": "explicit"}}


# Strict structured-output schemas are a restricted subset of JSON Schema:
# validation keywords are rejected outright rather than ignored, so a schema
# generated straight from pydantic fails the request with a 400.
_UNSUPPORTED_KEYWORDS = frozenset(
    {
        "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
        "minItems", "maxItems", "minLength", "maxLength", "pattern", "format",
        "default",
    }
)


def strict_schema(schema: Any) -> Any:
    """Rewrite a pydantic JSON schema into the strict structured-output subset.

    Three rules, applied everywhere in the tree: no unsupported validation
    keywords, no additional properties, and every declared property listed as
    required. The last is the surprising one -- strict mode has no concept of an
    optional field, so a field that pydantic made optional must be *required and
    nullable* instead. Pydantic already emits `anyOf: [T, null]` for `X | None`,
    and fields that merely carry a default are safe to demand outright because
    the model can return the empty value.

    The bounds this drops (confidence 0-1, rank 1-3) are not lost: pydantic still
    validates the parsed response, so an out-of-range value fails there exactly
    as it did before. Losing them from the schema costs a hint, not a guarantee.
    """
    if isinstance(schema, list):
        return [strict_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema

    cleaned = {
        key: strict_schema(value)
        for key, value in schema.items()
        if key not in _UNSUPPORTED_KEYWORDS
    }

    if isinstance(cleaned.get("properties"), dict):
        cleaned["additionalProperties"] = False
        cleaned["required"] = list(cleaned["properties"])

    return cleaned


@dataclass
class Completion:
    text: str
    model: str
    # Which upstream actually served this call. OpenRouter picks per request from
    # a pool whose measured throughput spans 18 to 940 tok/s for one model id, so
    # without recording this a slow analysis is indistinguishable from a slow
    # model -- which is exactly the confusion that hid a 20x latency spread.
    provider: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    # Of the prompt tokens: read back from a stored prompt, and stored by this call.
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    raw: dict[str, Any] = field(default_factory=dict)

    def as_json(self) -> Any:
        """Parse the response as JSON, tolerating a fenced code block.

        Models wrap JSON in ```json fences often enough that treating it as a
        parse failure would mean retrying requests that actually succeeded.
        """
        text = self.text.strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[-1].rsplit("```", 1)[0]
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise OpenRouterError(f"model did not return valid JSON: {exc}") from exc


class OpenRouterClient:
    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.AsyncClient | None = None,
        openai_client: httpx.AsyncClient | None = None,
    ):
        self.settings = settings or get_settings()
        self._client = client
        self._owns_client = client is None
        self._openai = openai_client
        self._owns_openai = openai_client is None
        # `embed` returns vectors only, so what they cost is added up here.
        self.embedding_cost_usd = 0.0
        # OpenAI stores every long prompt for reuse unless told not to, at 1.25 times
        # the input price. False stores only what `cache_breakpoint()` marks.
        self.store_every_prompt = True

    async def __aenter__(self) -> OpenRouterClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.settings.openrouter_base_url,
                # Read timeout sits above the slowest single call, not above a
                # whole analysis; the ceiling in Settings bounds the latter.
                #
                # 90s is generous against measured calls -- the slowest stage is
                # now evidence extraction at 5-12s -- but a single call is
                # exactly where a bad provider hurts, and allow_fallbacks only
                # helps when the request fails rather than crawls. It was 240s
                # when synthesis routinely took 106-190s.
                timeout=httpx.Timeout(90.0, connect=30.0),
                headers={
                    "Authorization": f"Bearer {self.settings.openrouter_api_key}",
                    "Content-Type": "application/json",
                    # OpenRouter attributes usage to these; they show up in the
                    # client's dashboard, which is his account, so they matter.
                    "HTTP-Referer": "https://vmlab.app",
                    "X-Title": "VMlab Phase 1",
                },
            )
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None
        if self._owns_openai and self._openai is not None:
            await self._openai.aclose()
            self._openai = None

    @property
    def openai(self) -> httpx.AsyncClient:
        """The OpenAI client, made on first use so OpenRouter-only setups never need a key."""
        if self._openai is None:
            if not self.settings.openai_api_key:
                raise OpenRouterError("an openai: model is configured but OPENAI_API_KEY is not set")
            self._openai = httpx.AsyncClient(
                base_url=self.settings.openai_base_url,
                # Image edits take 11-45s; text calls are well under this.
                timeout=httpx.Timeout(120.0, connect=30.0),
                headers={"Authorization": f"Bearer {self.settings.openai_api_key}"},
            )
        return self._openai

    def _openai_cost(self, usage: dict[str, Any], model: str = "") -> float:
        """Chat cost from token usage; OpenAI reports tokens, not dollars.

        Counts all four rates: ordinary input, input read back from a stored
        prompt, input stored by this call, and output.
        """
        s = self.settings
        price_in, price_cached, price_write, price_out = OPENAI_PRICES.get(
            _openai_id(model) if is_openai(model) else model,
            (
                s.openai_price_prompt,
                s.openai_price_cached_prompt,
                s.openai_price_cache_write,
                s.openai_price_completion,
            ),
        )
        details = usage.get("prompt_tokens_details") or {}
        prompt = usage.get("prompt_tokens", 0) or 0
        cached = details.get("cached_tokens") or 0
        written = details.get("cache_write_tokens") or 0
        completion = usage.get("completion_tokens", 0) or 0
        return (
            (prompt - cached - written) * price_in
            + cached * price_cached
            + written * price_write
            + completion * price_out
        ) / 1_000_000

    def _openai_image_cost(self, usage: dict[str, Any]) -> float:
        s = self.settings
        details = usage.get("input_tokens_details") or {}
        text_in = details.get("text_tokens", 0) or 0
        image_in = details.get("image_tokens", 0) or 0
        out = usage.get("output_tokens", 0) or 0
        return (
            text_in * s.openai_image_price_text_in
            + image_in * s.openai_image_price_image_in
            + out * s.openai_image_price_image_out
        ) / 1_000_000

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("use OpenRouterClient as an async context manager")
        return self._client

    # -- chat ---------------------------------------------------------------

    def _routing(self) -> dict[str, Any] | None:
        """Provider preferences for one request, or None to accept the default.

        Left unset, OpenRouter picks the cheapest endpoint serving a model. For
        openai/gpt-oss-120b that means choosing from a pool spanning 18 to 940
        tokens per second, which is how one analysis took 119s and the next 360s
        for identical work. Sorting by throughput under a price ceiling makes the
        speed predictable and the cost bounded.
        """
        settings = self.settings
        if not settings.provider_sort:
            return None
        return {
            "sort": settings.provider_sort,
            "max_price": {
                "prompt": settings.provider_max_price_prompt,
                "completion": settings.provider_max_price_completion,
            },
            "require_parameters": settings.provider_require_parameters,
            # Deliberately leaving allow_fallbacks at its default of true: a
            # provider going down should cost latency, not the whole analysis.
        }

    async def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float = 0.2,
        max_tokens: int = 2000,
        json_object: bool = False,
        json_schema: dict[str, Any] | None = None,
        schema_name: str = "response",
        reasoning: dict[str, Any] | None = None,
        timeout: float | None = None,
        hedge_after: float | None = None,
    ) -> Completion:
        """One chat call. `timeout` overrides the client's read timeout for a
        call known to be long -- the traffic-light inventory on a dense shelf
        writes 150+ objects and took over 120s on gpt-6.2-sol.

        `hedge_after` is for a call somebody is waiting on: after that many seconds a
        second copy is sent, and whichever answers first is used."""
        if hedge_after:
            return await self._first_answer(
                hedge_after,
                model=model, messages=messages, temperature=temperature, max_tokens=max_tokens,
                json_object=json_object, json_schema=json_schema, schema_name=schema_name,
                reasoning=reasoning, timeout=timeout,
            )
        if is_openai(model):
            return await self._complete_openai(
                model=model,
                messages=messages,
                max_tokens=max_tokens,
                json_object=json_object,
                json_schema=json_schema,
                schema_name=schema_name,
                reasoning=reasoning,
                timeout=timeout,
            )
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            # Ask OpenRouter to return real token counts and cost rather than
            # us guessing from the text length.
            "usage": {"include": True},
        }
        # A strict schema is enforced by the provider's decoder, so the response
        # cannot be malformed; json_object only asks for "some JSON" and leaves
        # the shape to chance, and a wrong shape costs a full retry.
        if json_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "strict": True, "schema": json_schema},
            }
        elif json_object:
            payload["response_format"] = {"type": "json_object"}

        if reasoning is not None:
            # Hidden reasoning tokens are generated at the same rate as visible
            # ones, so on a slow endpoint they are pure latency. Takes either
            # {"effort": "low"} to shorten the thinking or {"enabled": False} to
            # turn it off for a stage that does not need it.
            payload["reasoning"] = reasoning

        routing = self._routing()
        if routing is not None:
            payload["provider"] = routing

        response = await self._post_with_retry(self.client, model, payload, timeout)
        if response.status_code >= 400:
            raise OpenRouterError(f"{model} returned {response.status_code}: {response.text[:400]}")

        body = response.json()
        if "choices" not in body or not body["choices"]:
            raise OpenRouterError(f"{model} returned no choices: {str(body)[:400]}")

        usage = body.get("usage") or {}
        return Completion(
            text=body["choices"][0]["message"].get("content") or "",
            model=body.get("model", model),
            provider=body.get("provider") or "",
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
            cost_usd=float(usage.get("cost") or 0.0),
            raw=body,
        )

    async def _first_answer(self, after: float, **call: Any) -> Completion:
        """Send the call again if it is slow; the first good answer wins.

        The other copy is dropped, but the provider may well charge for it, so a doubled
        call counts double in the cost.
        """
        tasks = {asyncio.create_task(OpenRouterClient.complete(self, **call))}
        try:
            done, waiting = await asyncio.wait(tasks, timeout=after)
            if not done:
                logger.info("%s has not answered in %.0fs; sending a second copy", call["model"], after)
                tasks.add(asyncio.create_task(OpenRouterClient.complete(self, **call)))
                done, waiting = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                if waiting and all(task.exception() for task in done):
                    done, waiting = await asyncio.wait(waiting)
            answer = next((task for task in done if not task.exception()), next(iter(done))).result()
            answer.cost_usd *= len(tasks)
            return answer
        finally:
            for task in tasks:
                task.cancel()

    async def _complete_openai(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        max_tokens: int,
        json_object: bool,
        json_schema: dict[str, Any] | None,
        schema_name: str,
        reasoning: dict[str, Any] | None,
        timeout: float | None = None,
    ) -> Completion:
        """The same chat call, sent to OpenAI's API directly.

        Differences from OpenRouter, each found on a live call to gpt-6.2-sol:
        `max_completion_tokens` replaces `max_tokens`; temperature other than
        the default 1 is rejected outright, so it is not sent (retries vary
        anyway at that temperature); reasoning is `reasoning_effort`; and there
        is no cost field, so cost comes from the token counts.
        """
        payload: dict[str, Any] = {
            "model": _openai_id(model),
            "messages": messages,
            "max_completion_tokens": max_tokens,
        }
        if json_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "strict": True, "schema": json_schema},
            }
        elif json_object:
            payload["response_format"] = {"type": "json_object"}
        effort = _openai_effort(reasoning)
        if effort:
            payload["reasoning_effort"] = effort
        if not self.store_every_prompt:
            payload["prompt_cache_options"] = {"mode": "explicit"}

        response = await self._post_with_retry(self.openai, model, payload, timeout)
        if response.status_code >= 400:
            raise OpenRouterError(f"{model} returned {response.status_code}: {response.text[:400]}")
        body = response.json()
        if not body.get("choices"):
            raise OpenRouterError(f"{model} returned no choices: {str(body)[:400]}")
        usage = body.get("usage") or {}
        details = usage.get("prompt_tokens_details") or {}
        return Completion(
            text=body["choices"][0]["message"].get("content") or "",
            model=body.get("model", model),
            provider="openai",
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
            cached_tokens=details.get("cached_tokens") or 0,
            cache_write_tokens=details.get("cache_write_tokens") or 0,
            cost_usd=self._openai_cost(usage, model),
            raw=body,
        )

    async def _post_with_retry(
        self,
        http: httpx.AsyncClient,
        model: str,
        payload: dict[str, Any],
        timeout: float | None = None,
    ) -> httpx.Response:
        # Retry transient failures. Without this a single dropped connection
        # ends an analysis that has already paid for every stage before it --
        # a real run died on a ConnectTimeout during evidence extraction while
        # the provider was healthy a second later. Only network faults and the
        # provider's own retryable statuses qualify; a 400 is our bug and
        # repeating it just costs money.
        delay = 2.0
        for attempt in range(3):
            try:
                response = await http.post(
                    "/chat/completions",
                    json=payload,
                    timeout=(
                        httpx.Timeout(timeout, connect=30.0)
                        if timeout
                        else httpx.USE_CLIENT_DEFAULT
                    ),
                )
            except httpx.TransportError as exc:
                if attempt == 2:
                    raise OpenRouterError(
                        f"{model} unreachable after 3 attempts: {type(exc).__name__}"
                    ) from exc
                logger.warning(
                    "%s transport error (%s), retrying in %.0fs (attempt %d/3)",
                    model, type(exc).__name__, delay, attempt + 1,
                )
                await asyncio.sleep(delay)
                delay = min(delay * 2, 20.0)
                continue

            if response.status_code not in (429, 502, 503, 529):
                break
            if attempt == 2:
                break
            # Capped: a provider may ask for five minutes, and a review gives up after
            # three. Trying sooner is free, since a refused call costs nothing.
            wait = min(float(response.headers.get("retry-after") or delay), MAX_RETRY_WAIT)
            logger.warning(
                "%s returned %s, retrying in %.0fs (attempt %d/3)",
                model, response.status_code, wait, attempt + 1,
            )
            await asyncio.sleep(wait)
            delay = min(delay * 2, 20.0)
        return response

    async def generate_image(
        self,
        *,
        model: str,
        prompt: str,
        image_bytes: bytes,
        mime_type: str = "image/jpeg",
        size: str | None = None,
        quality: str | None = None,
        complexity: str | None = None,
        markup: bytes | None = None,
    ) -> tuple[bytes, str, Completion]:
        """Edit a photograph with an image-output model; return the new image.

        `size` ("WIDTHxHEIGHT"), `quality`, `complexity` and `markup` (marks drawn on a
        transparent PNG as large as the photo) exist at OpenAI only. Other providers
        ignore them. Without them the request is the same as before they existed.

        The photo goes in as an image part and the model is asked for image
        output. OpenRouter returns generated images as base64 data URLs on
        `message.images`, not in `content`, so they are read from the raw
        body. Raises OpenRouterError if the model answers without an image --
        a text-only reply ("I can't edit this") is a failure, not a result.
        """
        if is_openai(model):
            return await self._generate_image_openai(
                model=model, prompt=prompt, image_bytes=image_bytes, mime_type=mime_type,
                size=size, quality=quality, complexity=complexity, markup=markup,
            )
        encoded = base64.b64encode(image_bytes).decode("ascii")
        payload: dict[str, Any] = {
            "model": model,
            "modalities": ["image", "text"],
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{encoded}"}},
                    ],
                }
            ],
            "usage": {"include": True},
        }
        response = await self.client.post("/chat/completions", json=payload)
        if response.status_code >= 400:
            raise OpenRouterError(f"{model} returned {response.status_code}: {response.text[:400]}")
        body = response.json()
        choices = body.get("choices") or []
        if not choices:
            raise OpenRouterError(f"{model} returned no choices: {str(body)[:400]}")
        message = choices[0].get("message") or {}
        images = message.get("images") or []
        url = ((images[0] or {}).get("image_url") or {}).get("url", "") if images else ""
        if not url.startswith("data:") or ";base64," not in url:
            said = (message.get("content") or "")[:200]
            raise OpenRouterError(f"{model} returned no image" + (f": {said}" if said else ""))
        header, data = url.split(",", 1)
        out_mime = header[5:].split(";", 1)[0] or "image/png"
        usage = body.get("usage") or {}
        completion = Completion(
            text=message.get("content") or "",
            model=body.get("model", model),
            provider=body.get("provider") or "",
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
            cost_usd=float(usage.get("cost") or 0.0),
            raw={"model": body.get("model"), "usage": usage},
        )
        return base64.b64decode(data), out_mime, completion

    async def _generate_image_openai(
        self,
        *,
        model: str,
        prompt: str,
        image_bytes: bytes,
        mime_type: str,
        size: str | None = None,
        quality: str | None = None,
        complexity: str | None = None,
        markup: bytes | None = None,
    ) -> tuple[bytes, str, Completion]:
        """Edit the photo with an OpenAI image model (`/images/edits`).

        gpt-image-2.6-flare was chosen over -sunburst on 2026-12-16: on the same
        prompt and photos it kept the real fixtures (sunburst swapped a table
        base) and took 11-16s against 38-44s, at the same token count.
        """
        extension = {"image/png": "png", "image/webp": "webp"}.get(mime_type, "jpg")
        data = {
            "model": _openai_id(model),
            "prompt": prompt,
            "size": size or "auto",
            "quality": quality or self.settings.openai_image_quality,
        }
        if complexity:
            data["complexity"] = complexity
        files = {"image[]": (f"photo.{extension}", image_bytes, mime_type)}
        if markup:
            files["markup"] = ("marks.png", markup, "image/png")
        response = await self.openai.post("/images/edits", data=data, files=files)
        if response.status_code >= 400:
            raise OpenRouterError(f"{model} returned {response.status_code}: {response.text[:400]}")
        body = response.json()
        items = body.get("data") or []
        encoded = (items[0] or {}).get("b64_json") if items else None
        if not encoded:
            raise OpenRouterError(f"{model} returned no image: {str(body)[:200]}")
        usage = body.get("usage") or {}
        completion = Completion(
            text="",
            model=model,
            provider="openai",
            prompt_tokens=usage.get("input_tokens", 0),
            completion_tokens=usage.get("output_tokens", 0),
            cost_usd=self._openai_image_cost(usage),
            raw={"model": model, "usage": usage},
        )
        out_mime = {"jpeg": "image/jpeg", "webp": "image/webp"}.get(body.get("output_format", ""), "image/png")
        return base64.b64decode(encoded), out_mime, completion

    async def describe_image(
        self,
        *,
        image_bytes: bytes,
        mime_type: str,
        system_prompt: str,
        user_prompt: str,
        model: str | None = None,
        max_tokens: int = 3000,
    ) -> Completion:
        """Single vision call over an already-resized image."""
        encoded = base64.b64encode(image_bytes).decode("ascii")
        return await self.complete(
            model=model or self.settings.vision_model,
            messages=[
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_prompt},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{mime_type};base64,{encoded}"},
                        },
                    ],
                },
            ],
            max_tokens=max_tokens,
            json_object=True,
        )

    # -- embeddings ---------------------------------------------------------

    def _count_embedding(self, model: str, tokens: int, cost_usd: float) -> None:
        self.embedding_cost_usd += cost_usd

    async def embed(self, texts: list[str], *, model: str | None = None) -> list[list[float]]:
        """Embed a batch of texts.

        Returned in request order. Callers rely on that to zip embeddings back
        onto their chunks, so the ordering is re-established from each item's
        index rather than trusted to arrive sorted.
        """
        if not texts:
            return []

        # Bulk ingestion embeds thousands of chunks back to back and reliably
        # trips provider rate limits partway through. Without backoff a whole
        # document is lost to one 429 -- which is exactly what happened on the
        # first full corpus run, costing 7 documents including the largest.
        model = model or self.settings.embedding_model
        if is_openai(model):
            http, expected = self.openai, self.settings.knowledge_embedding_dimensions
            payload = {"model": _openai_id(model), "input": texts, "dimensions": expected}
        else:
            http, expected = self.client, self.settings.embedding_dimensions
            payload = {"model": model, "input": texts}
        delay = 2.0
        for attempt in range(5):
            try:
                response = await http.post("/embeddings", json=payload)
            except httpx.TransportError as exc:
                # One dropped connection here used to end a whole review that had
                # already paid for its evidence step.
                if attempt >= 2:
                    raise OpenRouterError(
                        f"embeddings unreachable after {attempt + 1} attempts: {type(exc).__name__}"
                    ) from exc
                logger.warning("embeddings connection dropped (%s), retrying", type(exc).__name__)
                await asyncio.sleep(min(delay, 1.0))
                continue
            if response.status_code not in (429, 502, 503, 529):
                break
            if attempt == 4:
                raise OpenRouterError(
                    f"embeddings still rate-limited after 5 attempts "
                    f"({response.status_code})"
                )
            # Honour Retry-After when the provider sends one; otherwise back off
            # exponentially.
            wait = float(response.headers.get("retry-after") or delay)
            logger.warning(
                "embeddings %s, retrying in %.0fs (attempt %d/5)",
                response.status_code, wait, attempt + 1,
            )
            await asyncio.sleep(wait)
            delay = min(delay * 2, 30.0)

        if response.status_code >= 400:
            raise OpenRouterError(f"embeddings returned {response.status_code}: {response.text[:400]}")

        body = response.json()
        tokens = (body.get("usage") or {}).get("total_tokens") or 0
        if is_openai(model):
            price = OPENAI_EMBEDDING_PRICES.get(_openai_id(model), 0.13)
            self._count_embedding(model, tokens, tokens * price / 1_000_000)
        data = body.get("data") or []
        if len(data) != len(texts):
            raise OpenRouterError(f"expected {len(texts)} embeddings, got {len(data)}")

        ordered = sorted(data, key=lambda item: item.get("index", 0))
        vectors = [item["embedding"] for item in ordered]

        if vectors and len(vectors[0]) != expected:
            raise OpenRouterError(
                f"embedding model returned {len(vectors[0])} dimensions, "
                f"but the schema expects {expected} -- re-embedding and a migration "
                f"are both needed to change this"
            )
        return vectors
