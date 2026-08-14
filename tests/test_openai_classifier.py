"""
These tests never touch the network - a fake client stands in for the
real `openai.OpenAI` client, so what's actually verified here is:
prompt construction reaches the client, response parsing, category
validation, confidence clamping, and failure -> safe-fallback behavior.

Whether a *real* call to OpenAI's API succeeds and returns something
this code can parse is NOT covered by these tests and cannot be,
without live network access and a real API key.
"""
import json

import pytest

from app.agents.openai_classifier import OpenAIClassifier


class FakeChoice:
    def __init__(self, content):
        self.message = type("Message", (), {"content": content})()


class FakeCompletion:
    def __init__(self, content):
        self.choices = [FakeChoice(content)]


class FakeCompletionsAPI:
    """Records the last call's kwargs and returns a canned response
    (or raises), so tests can assert on prompt construction too."""

    def __init__(self, response_content=None, raise_exception=None):
        self._response_content = response_content
        self._raise_exception = raise_exception
        self.last_call_kwargs = None

    def create(self, **kwargs):
        self.last_call_kwargs = kwargs
        if self._raise_exception is not None:
            raise self._raise_exception
        return FakeCompletion(self._response_content)


class FakeChat:
    def __init__(self, completions_api):
        self.completions = completions_api


class FakeOpenAIClient:
    def __init__(self, response_content=None, raise_exception=None):
        self.completions_api = FakeCompletionsAPI(response_content, raise_exception)
        self.chat = FakeChat(self.completions_api)


def make_classifier(response_content=None, raise_exception=None):
    client = FakeOpenAIClient(response_content, raise_exception)
    classifier = OpenAIClassifier(model="fake-model", client=client)
    return classifier, client


def test_parses_valid_json_response():
    classifier, _ = make_classifier(
        response_content=json.dumps({"category": "billing", "confidence": 0.87})
    )
    result = classifier.classify("Refund request", "Charged twice for one order.")
    assert result.category == "billing"
    assert result.confidence == 0.87


def test_sends_title_and_description_to_the_model():
    classifier, client = make_classifier(
        response_content=json.dumps({"category": "general", "confidence": 0.5})
    )
    classifier.classify("My title here", "My description here")

    sent_messages = client.completions_api.last_call_kwargs["messages"]
    user_message = sent_messages[-1]["content"]
    assert "My title here" in user_message
    assert "My description here" in user_message


def test_clamps_confidence_above_one():
    classifier, _ = make_classifier(
        response_content=json.dumps({"category": "technical", "confidence": 1.7})
    )
    result = classifier.classify("t", "d")
    assert result.confidence == 1.0


def test_clamps_confidence_below_zero():
    classifier, _ = make_classifier(
        response_content=json.dumps({"category": "technical", "confidence": -0.3})
    )
    result = classifier.classify("t", "d")
    assert result.confidence == 0.0


def test_falls_back_on_unknown_category():
    classifier, _ = make_classifier(
        response_content=json.dumps({"category": "not_a_real_category", "confidence": 0.9})
    )
    result = classifier.classify("t", "d")
    assert result.category == "general"
    assert result.confidence == 0.0


def test_falls_back_on_malformed_json():
    classifier, _ = make_classifier(response_content="this is not json at all")
    result = classifier.classify("t", "d")
    assert result.category == "general"
    assert result.confidence == 0.0


def test_falls_back_on_missing_fields():
    classifier, _ = make_classifier(response_content=json.dumps({"category": "billing"}))
    result = classifier.classify("t", "d")
    assert result.category == "general"
    assert result.confidence == 0.0


def test_falls_back_when_client_raises():
    classifier, _ = make_classifier(raise_exception=ConnectionError("network unreachable"))
    result = classifier.classify("t", "d")
    assert result.category == "general"
    assert result.confidence == 0.0


def test_fallback_confidence_is_always_below_default_threshold():
    # Any failure must escalate, never silently continue - see
    # app/config.py's classification_confidence_threshold default (0.6).
    classifier, _ = make_classifier(raise_exception=RuntimeError("boom"))
    result = classifier.classify("t", "d")
    assert result.confidence < 0.6
