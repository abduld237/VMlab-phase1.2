"""KNOWLEDGE_MODE=text must bring back the review as it was before the multimodal one.

It is the switch for "put the old version back", so it has to be the old version: every
prompt, model and setting sent to the models is compared with `golden/text_mode.json`,
recorded from commit 27bce01, the last one before the multimodal knowledge base.

If one of the old prompts is changed on purpose, record the file again:
    python tests/test_text_mode.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from test_pipeline import StubClient  # noqa: E402

from vmlab.config import get_settings  # noqa: E402
from vmlab.graph.pipeline import run_analysis  # noqa: E402
from vmlab.retrieval.retriever import RetrievedChunk  # noqa: E402

GOLDEN = Path(__file__).parent / "golden" / "text_mode.json"
# The models the live site runs, whatever this machine's .env says.
LIVE = {"VISION_MODEL": "openai:gpt-6.2-sol", "REASONING_MODEL": "openai:gpt-6.2-sol"}


class Recorder(StubClient):
    """The stand-in client, keeping everything each call was asked."""

    def __init__(self):
        super().__init__()
        self.calls: list[dict] = []

    async def complete(self, *, model, messages, **kwargs):
        sent = {k: v for k, v in kwargs.items() if v is not None}
        self.calls.append(json.loads(json.dumps({"model": model, "messages": messages, **sent})))
        return await super().complete(model=model, messages=messages, **kwargs)


class OldSearch:
    async def search(self, *, domain, **kwargs):
        return [
            RetrievedChunk(
                id=f"{domain}-{n}", document_id=f"VMLAB-KB-{n}", title=f"Guide {n}", domain=domain,
                authority="canonical", content=f"Guidance {n} for {domain}.", section_path=None,
                page=n, rule_ids=[f"PPS-03{n}"], distance=0.1 * n,
            )
            for n in (1, 2)
        ]


async def record() -> list[dict]:
    os.environ.update(LIVE)
    get_settings.cache_clear()
    client = Recorder()
    await run_analysis(
        client=client, retriever=OldSearch(), image_bytes=b"fake", tenant_id=None,
        quality_flags=["slightly blurred"], display_type="end-cap", campaign_objective="Sell more tea",
        hero_product="Tea", brand_context={"brand_name": "Acme", "tone_of_voice": "Warm"},
        priorities={"creative_vm": 50, "retail_psychology": 30, "commercial": 20},
        guidance={"creative_vm": ["Name the shelf"]},
    )
    return sorted(client.calls, key=lambda call: json.dumps(call, sort_keys=True))


async def test_text_mode_sends_exactly_what_the_old_version_sent(monkeypatch):
    for name, value in LIVE.items():
        monkeypatch.setenv(name, value)  # so that they are put back afterwards
    now, before = await record(), json.loads(GOLDEN.read_text())
    get_settings.cache_clear()
    assert [call["schema_name"] for call in now] == [call["schema_name"] for call in before]
    for new, old in zip(now, before, strict=True):
        for key in old.keys() | new.keys():
            assert new.get(key) == old.get(key), f"{old['schema_name']}: {key} has changed"


if __name__ == "__main__":
    GOLDEN.parent.mkdir(exist_ok=True)
    GOLDEN.write_text(json.dumps(asyncio.run(record()), indent=1, ensure_ascii=False) + "\n")
    print(f"recorded {GOLDEN}")
