from app.agents.classifier import HeuristicClassifier
from app.agents.graph import default_classifier
from app.agents.openai_classifier import OpenAIClassifier
from app.config import Settings


def test_falls_back_to_heuristic_when_no_api_key_configured():
    settings = Settings(openai_api_key=None)
    classifier = default_classifier(settings_override=settings)
    assert isinstance(classifier, HeuristicClassifier)


def test_uses_openai_classifier_when_api_key_configured():
    settings = Settings(openai_api_key="fake-key-for-test", openai_model="fake-model")
    classifier = default_classifier(settings_override=settings)
    assert isinstance(classifier, OpenAIClassifier)
