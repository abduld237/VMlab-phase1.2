"""Direct-OpenAI routing: what goes on the wire, and what it costs.

Every rule here came from a live call to gpt-6.2-sol on 2026-12-16: it rejects
any temperature but the default, takes `max_completion_tokens` and
`reasoning_effort` (low at the bottom, no "none"), and reports no cost.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import sys

import httpx
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from vmlab.config import Settings  # noqa: E402
from vmlab.models.openrouter import OpenRouterClient, OpenRouterError, is_openai  # noqa: E402


def _never(request: httpx.Request) -> httpx.Response:  # pragma: no cover - asserts routing
    raise AssertionError(f"an openai: model must not reach OpenRouter ({request.url})")


def _clients(handler):
    sent: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return handler(request)

    openrouter = httpx.AsyncClient(transport=httpx.MockTransport(_never), base_url="https://openrouter.test")
    openai = httpx.AsyncClient(transport=httpx.MockTransport(record), base_url="https://openai.test")
    return openrouter, openai, sent


def _chat_reply(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": "gpt-6.2-sol",
            "choices": [{"message": {"content": "{\"ok\": true}"}}],
            "usage": {
                "prompt_tokens": 1_000_000,
                "completion_tokens": 100_000,
                "prompt_tokens_details": {"cached_tokens": 200_000},
            },
        },
    )


SETTINGS = Settings(openai_api_key="test-key")


def test_prefix_decides_the_provider():
    assert is_openai("openai:gpt-6.2-sol")
    assert not is_openai("openai/gpt-6.2-sol"), "OpenRouter's own id stays on OpenRouter"
    assert not is_openai("google/gemini-3.8-flash")


async def test_chat_payload_is_translated_for_openai():
    openrouter, openai, sent = _clients(_chat_reply)
    async with OpenRouterClient(settings=SETTINGS, client=openrouter, openai_client=openai) as client:
        completion = await client.complete(
            model="openai:gpt-6.2-sol",
            messages=[{"role": "user", "content": "hi"}],
            temperature=0.5,
            max_tokens=1234,
            json_schema={"type": "object", "properties": {}},
            reasoning={"effort": "low"},
        )

    body = json.loads(sent[0].content)
    assert sent[0].url.path.endswith("/chat/completions")
    assert body["model"] == "gpt-6.2-sol", "prefix stripped"
    assert body["max_completion_tokens"] == 1234 and "max_tokens" not in body
    assert "temperature" not in body, "gpt-6.2-sol rejects any temperature but 1"
    assert body["reasoning_effort"] == "low" and "reasoning" not in body
    assert "provider" not in body and "usage" not in body, "OpenRouter-only fields"
    assert body["response_format"]["json_schema"]["strict"] is True
    assert completion.provider == "openai"
    assert completion.as_json() == {"ok": True}


async def test_cost_is_computed_from_tokens():
    openrouter, openai, _ = _clients(_chat_reply)
    async with OpenRouterClient(settings=SETTINGS, client=openrouter, openai_client=openai) as client:
        completion = await client.complete(model="openai:gpt-6.2-sol", messages=[])
    # 800k uncached at $2 + 200k cached at $0.10 + 100k out at $10
    assert completion.cost_usd == pytest.approx(1.6 + 0.02 + 1.0)


async def test_thinking_off_becomes_the_lowest_accepted_effort():
    openrouter, openai, sent = _clients(_chat_reply)
    async with OpenRouterClient(settings=SETTINGS, client=openrouter, openai_client=openai) as client:
        await client.complete(model="openai:gpt-6.2-sol", messages=[], reasoning={"enabled": False})
    assert json.loads(sent[0].content)["reasoning_effort"] == "low"


async def test_an_openai_model_without_a_key_fails_clearly():
    async with OpenRouterClient(settings=Settings(openai_api_key="")) as client:
        with pytest.raises(OpenRouterError, match="OPENAI_API_KEY"):
            await client.complete(model="openai:gpt-6.2-sol", messages=[])


async def test_image_edits_go_to_the_images_endpoint_and_are_costed():
    png = base64.b64encode(b"\x89PNG fake").decode()

    def reply(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": [{"b64_json": png}],
                "output_format": "png",
                "usage": {
                    "input_tokens_details": {"text_tokens": 600, "image_tokens": 1500},
                    "output_tokens": 1600,
                },
            },
        )

    openrouter, openai, sent = _clients(reply)
    async with OpenRouterClient(settings=SETTINGS, client=openrouter, openai_client=openai) as client:
        data, mime, completion = await client.generate_image(
            model="openai:gpt-image-2.6-flare", prompt="tidy it", image_bytes=b"jpegbytes"
        )

    request = sent[0]
    assert request.url.path.endswith("/images/edits")
    form = request.content.decode("latin-1")
    assert 'name="model"' in form and "gpt-image-2.6-flare" in form and "openai:" not in form
    assert 'name="image[]"' in form
    assert data == b"\x89PNG fake" and mime == "image/png"
    # 600 x $5 + 1500 x $8 + 1600 x $30, per million
    assert completion.cost_usd == pytest.approx((600 * 5 + 1500 * 8 + 1600 * 30) / 1e6)


async def test_an_image_reply_without_an_image_is_a_failure():
    openrouter, openai, _ = _clients(lambda r: httpx.Response(200, json={"data": []}))
    async with OpenRouterClient(settings=SETTINGS, client=openrouter, openai_client=openai) as client:
        with pytest.raises(OpenRouterError, match="no image"):
            await client.generate_image(model="openai:gpt-image-2.6-flare", prompt="p", image_bytes=b"x")


# ----------------------------------------------- added for the multimodal review ----


async def test_storing_a_prompt_is_counted_and_reading_it_back_is_cheap():
    def reply(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "{}"}}],
            "usage": {
                "prompt_tokens": 1_000_000, "completion_tokens": 100_000,
                "prompt_tokens_details": {"cached_tokens": 200_000, "cache_write_tokens": 300_000},
            },
        })

    openrouter, openai, _ = _clients(reply)
    async with OpenRouterClient(settings=SETTINGS, client=openrouter, openai_client=openai) as client:
        sol = await client.complete(model="openai:gpt-6.2-sol", messages=[])
        astra = await client.complete(model="openai:gpt-6.3-astra", messages=[])
    # 500k new at $2, 200k read back at $0.10, 300k stored at $2.50, 100k out at $10
    assert sol.cost_usd == pytest.approx(1.0 + 0.02 + 0.75 + 1.0)
    assert (sol.cached_tokens, sol.cache_write_tokens) == (200_000, 300_000)
    assert astra.cost_usd == pytest.approx(4.0 + 0.08 + 3.0 + 4.0), "each model at its own price"


async def test_only_marked_prompts_are_stored_when_asked():
    openrouter, openai, sent = _clients(_chat_reply)
    async with OpenRouterClient(settings=SETTINGS, client=openrouter, openai_client=openai) as client:
        await client.complete(model="openai:gpt-6.2-sol", messages=[])
        client.store_every_prompt = False
        await client.complete(model="openai:gpt-6.2-sol", messages=[])
    assert "prompt_cache_options" not in json.loads(sent[0].content), "today's review is left as it was"
    assert json.loads(sent[1].content)["prompt_cache_options"] == {"mode": "explicit"}


async def test_openai_embeddings_come_back_in_order_and_are_costed():
    def reply(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "data": [{"index": 1, "embedding": [2.0] * 1024}, {"index": 0, "embedding": [1.0] * 1024}],
            "usage": {"total_tokens": 1_000_000},
        })

    openrouter, openai, sent = _clients(reply)
    async with OpenRouterClient(settings=SETTINGS, client=openrouter, openai_client=openai) as client:
        vectors = await client.embed(["a", "b"], model="openai:text-embedding-3-large")
    assert json.loads(sent[0].content) == {
        "model": "text-embedding-3-large", "input": ["a", "b"], "dimensions": 1024,
    }
    assert [vector[0] for vector in vectors] == [1.0, 2.0]
    assert client.embedding_cost_usd == pytest.approx(0.13)


async def test_a_dropped_connection_does_not_lose_the_embeddings():
    tries = 0

    def reply(request: httpx.Request) -> httpx.Response:
        nonlocal tries
        tries += 1
        if tries == 1:
            raise httpx.ConnectError("dropped")
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0] * 1024}]})

    openrouter, openai, _ = _clients(reply)
    async with OpenRouterClient(settings=SETTINGS, client=openrouter, openai_client=openai) as client:
        assert len(await client.embed(["a"], model="openai:text-embedding-3-large")) == 1
    assert tries == 2


def _slow_first(delays: list[float], statuses: list[int] | None = None):
    """Answers that take the given number of seconds each, in order."""
    calls: list[int] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        number = len(calls)
        calls.append(number)
        await asyncio.sleep(delays[number])
        if statuses and statuses[number] != 200:
            return httpx.Response(statuses[number], text="no")
        return httpx.Response(200, json={
            "choices": [{"message": {"content": json.dumps({"copy": number})}}],
            "usage": {"prompt_tokens": 1_000_000},
        })

    return handler, calls


async def test_a_slow_call_gets_a_second_copy_and_is_charged_twice():
    handler, calls = _slow_first([5.0, 0.01])
    openrouter, openai, _ = _clients(_chat_reply)
    openai = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://openai.test")
    async with OpenRouterClient(settings=SETTINGS, client=openrouter, openai_client=openai) as client:
        answer = await asyncio.wait_for(
            client.complete(model="openai:gpt-6.2-sol", messages=[], hedge_after=0.05), timeout=2
        )
    assert answer.as_json() == {"copy": 1} and len(calls) == 2
    assert answer.cost_usd == pytest.approx(2 * 2.0)


async def test_a_quick_call_is_sent_once():
    handler, calls = _slow_first([0.01, 0.01])
    openai = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://openai.test")
    openrouter, _, _ = _clients(_chat_reply)
    async with OpenRouterClient(settings=SETTINGS, client=openrouter, openai_client=openai) as client:
        answer = await client.complete(model="openai:gpt-6.2-sol", messages=[], hedge_after=0.5)
    assert len(calls) == 1 and answer.cost_usd == pytest.approx(2.0)


async def test_when_one_copy_fails_the_other_still_answers():
    handler, calls = _slow_first([0.1, 0.2], [400, 200])
    openai = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://openai.test")
    openrouter, _, _ = _clients(_chat_reply)
    async with OpenRouterClient(settings=SETTINGS, client=openrouter, openai_client=openai) as client:
        answer = await client.complete(model="openai:gpt-6.2-sol", messages=[], hedge_after=0.03)
    assert answer.as_json() == {"copy": 1} and len(calls) == 2
