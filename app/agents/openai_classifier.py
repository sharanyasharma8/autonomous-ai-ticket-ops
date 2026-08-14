"""
LLM-based classifier.

`OpenAIClassifier` satisfies the same `Classifier` protocol as
`HeuristicClassifier` - the orchestration graph doesn't know or care
which one it's using.

The OpenAI client is injectable specifically so this file's parsing,
validation, and failure-handling logic can be unit tested without any
network access or API key (see tests/test_openai_classifier.py). The
one thing that genuinely cannot be verified without live network access
is whether a real call to OpenAI's API succeeds and returns what we
expect - that's on you to confirm with a real key.

Failure philosophy: any error here (network failure, malformed
response, an invalid category, an unparseable JSON body) degrades to
ClassificationResult(category="general", confidence=0.0) rather than
raising. Confidence 0.0 is always below the routing threshold, so a
classification failure safely escalates the ticket for human review
instead of silently mis-routing it or crashing the worker.
"""
import json
import logging

from app.agents.classifier import ClassificationResult, VALID_CATEGORIES

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = f"""You are a support ticket classifier for an IT/customer operations team.

Classify the ticket into exactly one of these categories: {", ".join(sorted(VALID_CATEGORIES))}.

Respond with ONLY a JSON object in this exact shape, no other text:
{{"category": "<one of the categories above>", "confidence": <float between 0.0 and 1.0>}}

confidence should reflect how certain you are the category is correct,
not how urgent or severe the ticket is."""

_FALLBACK = ClassificationResult(category="general", confidence=0.0)


class OpenAIClassifier:
    def __init__(self, api_key: str | None = None, model: str = "gpt-4.1-mini", client=None):
        if client is not None:
            self._client = client
        else:
            # Imported lazily so the `openai` package is only required
            # when this class is actually instantiated without an
            # injected client (e.g. real usage, not tests).
            from openai import OpenAI

            self._client = OpenAI(api_key=api_key)
        self._model = model

    def classify(self, title: str, description: str) -> ClassificationResult:
        try:
            response = self._client.chat.completions.create(
                model=self._model,
                temperature=0,
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system", "content": _SYSTEM_PROMPT},
                    {"role": "user", "content": f"Title: {title}\n\nDescription: {description}"},
                ],
            )
            content = response.choices[0].message.content
        except Exception:
            logger.exception("OpenAI classification request failed")
            return _FALLBACK

        try:
            data = json.loads(content)
            category = data["category"]
            confidence = float(data["confidence"])
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            logger.warning("OpenAI classification response was not valid JSON: %r", content)
            return _FALLBACK

        if category not in VALID_CATEGORIES:
            logger.warning("OpenAI classification returned unknown category: %r", category)
            return _FALLBACK

        confidence = max(0.0, min(1.0, confidence))
        return ClassificationResult(category=category, confidence=confidence)
