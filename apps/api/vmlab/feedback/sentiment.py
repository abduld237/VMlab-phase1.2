"""Classify feedback sentiment, and decide whether it needs a person to review it.

The client asked for feedback to be approved only when it is positive. The
design choice that matters is what happens to the rest: it is kept and held for
a workspace admin, never thrown away. Negative feedback is the most informative
thing a user can give the product, and discarding it would leave only the
feedback that says nothing needs to change.

Two rules make the gate safe:

* **Approval needs confidence.** A classifier's "positive" at 0.55 is a guess,
  and a guess should not skip review. Only positive above the configured
  threshold is approved automatically.
* **Failure is never approval.** A timeout, an outage or an unparseable answer
  leaves the feedback pending. The worst a broken classifier can do is give the
  admin more to read.

A rating with no written comment needs no model at all -- the person already
said what they thought -- so it is mapped directly and costs nothing.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from vmlab.config import get_settings
from vmlab.models.openrouter import OpenRouterClient, OpenRouterError, strict_schema

logger = logging.getLogger(__name__)

Sentiment = Literal["positive", "neutral", "negative"]
Approval = Literal["approved", "pending"]

# A rating on its own is unambiguous: the person chose the word themselves.
VERDICT_SENTIMENT: dict[str, Sentiment] = {
    "useful": "positive",
    "partly_useful": "neutral",
    "not_useful": "negative",
}

_VERDICT_WORDS = {"useful": "Useful", "partly_useful": "Partly useful", "not_useful": "Not useful"}


class SentimentResult(BaseModel):
    """The classifier's answer. Also the strict schema the model must fill."""

    sentiment: Sentiment
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str = Field(description="One short sentence on what the sentiment rests on")


@dataclass(frozen=True)
class Classification:
    """A sentiment plus what it cost to obtain."""

    result: SentimentResult
    cost_usd: float = 0.0
    model: str = ""


SYSTEM = """\
You classify feedback that a retail professional wrote about an AI review of
their shop display.

Decide the writer's sentiment towards the review itself:
- positive: they found it useful, accurate or helpful, overall.
- negative: they found it wrong, unhelpful, generic or missing the point, overall.
- neutral: mixed, factual, a question, or no clear view either way.

Judge what they think of the *review*, not the mood of the words. "The lighting
really is terrible, good catch" is positive about the review. Politely worded
criticism is still negative. When praise and criticism are balanced, choose
neutral and say so.

confidence is how sure you are, from 0 to 1. Be honest: short or ambiguous
feedback deserves a lower number.

Respond with a single JSON object matching the schema. No prose."""


def from_verdict(verdict: str) -> SentimentResult:
    """A rating with no comment: the person already said what they thought."""
    return SentimentResult(
        sentiment=VERDICT_SENTIMENT[verdict],
        confidence=1.0,
        reason=f"Rated “{_VERDICT_WORDS[verdict]}” with no comment.",
    )


async def classify(
    client: OpenRouterClient, *, verdict: str | None, text: str | None
) -> Classification | None:
    """Classify one piece of feedback, or return None if that was not possible.

    None is not an error to the caller. It means "leave this for a person", and
    the feedback is still saved.
    """
    if not text:
        return Classification(result=from_verdict(verdict)) if verdict else None

    settings = get_settings()
    rating = f"They also rated it “{_VERDICT_WORDS[verdict]}”.\n\n" if verdict else ""
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"{rating}Their written feedback:\n\n{text}"},
    ]
    try:
        completion = await asyncio.wait_for(
            client.complete(
                model=settings.sentiment_model,
                messages=messages,
                max_tokens=200,
                temperature=0.0,
                json_schema=strict_schema(SentimentResult.model_json_schema()),
                schema_name="sentiment",
            ),
            timeout=settings.sentiment_timeout_seconds,
        )
        result = SentimentResult.model_validate(completion.as_json())
    except (TimeoutError, OpenRouterError, ValidationError, ValueError) as exc:
        # Deliberately broad on the failure side and narrow on the success side:
        # anything short of a valid answer leaves the feedback for review.
        reason = "timed out" if isinstance(exc, TimeoutError) else type(exc).__name__
        logger.warning("feedback sentiment not classified: %s", reason)
        return None
    return Classification(result=result, cost_usd=completion.cost_usd, model=completion.model)


def decide(result: SentimentResult | None) -> Approval:
    """Approve only feedback the classifier is confidently positive about."""
    if result is None:
        return "pending"
    threshold = get_settings().sentiment_approval_threshold
    if result.sentiment == "positive" and result.confidence >= threshold:
        return "approved"
    return "pending"
