"""Feedback sentiment: the approval gate the client asked for.

Positive feedback is approved without review; everything else waits for an
admin. The rules worth pinning down are the ones that keep the gate safe:
confidence is required, and failure is never approval.
"""

import asyncio
import json

import pytest

from vmlab.feedback import sentiment
from vmlab.feedback.sentiment import SentimentResult
from vmlab.models.openrouter import Completion, OpenRouterError


class Stub:
    def __init__(self, payload=None, raises=None, delay=0.0):
        self.payload, self.raises, self.delay = payload, raises, delay
        self.calls = 0

    async def complete(self, **kwargs):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.raises:
            raise self.raises
        return Completion(text=json.dumps(self.payload), model="stub", cost_usd=0.0001)


def result(kind, confidence):
    return SentimentResult(sentiment=kind, confidence=confidence, reason="because")


@pytest.mark.parametrize(
    ("verdict", "expected"),
    [("useful", "positive"), ("partly_useful", "neutral"), ("not_useful", "negative")],
)
async def test_a_rating_alone_needs_no_model(verdict, expected):
    client = Stub()
    outcome = await sentiment.classify(client, verdict=verdict, text=None)
    assert outcome.result.sentiment == expected
    assert client.calls == 0, "a rating with no comment must not cost a model call"


async def test_written_feedback_is_classified_by_the_model():
    client = Stub({"sentiment": "negative", "confidence": 0.9, "reason": "Says the advice was generic."})
    outcome = await sentiment.classify(client, verdict=None, text="Too generic to act on.")
    assert outcome.result.sentiment == "negative"
    assert client.calls == 1


@pytest.mark.parametrize(
    "client",
    [
        Stub(raises=OpenRouterError("provider down")),
        Stub(payload={"sentiment": "ecstatic", "confidence": 0.9, "reason": "x"}),
        Stub(payload={"not": "the schema"}),
    ],
)
async def test_any_failure_to_classify_returns_nothing(client):
    """The caller treats None as "leave it for a person" -- never as approval."""
    assert await sentiment.classify(client, verdict=None, text="Great work") is None


async def test_a_slow_classifier_is_abandoned(monkeypatch):
    from vmlab.config import get_settings

    monkeypatch.setattr(get_settings(), "sentiment_timeout_seconds", 0.01)
    client = Stub({"sentiment": "positive", "confidence": 0.99, "reason": "x"}, delay=1.0)
    assert await sentiment.classify(client, verdict=None, text="Great") is None


def test_only_confident_positive_feedback_is_approved():
    assert sentiment.decide(result("positive", 0.95)) == "approved"
    assert sentiment.decide(result("positive", 0.70)) == "approved"
    assert sentiment.decide(result("positive", 0.69)) == "pending", "a guess must not skip review"
    assert sentiment.decide(result("neutral", 0.99)) == "pending"
    assert sentiment.decide(result("negative", 0.99)) == "pending"


def test_failure_is_never_approval():
    assert sentiment.decide(None) == "pending"
