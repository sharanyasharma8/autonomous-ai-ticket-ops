from app.agents.classifier import HeuristicClassifier


def test_classifies_billing_keywords():
    classifier = HeuristicClassifier()
    result = classifier.classify(
        "Refund not processed", "I was charged twice for the same subscription payment."
    )
    assert result.category == "billing"
    assert result.confidence > 0.3


def test_classifies_technical_keywords():
    classifier = HeuristicClassifier()
    result = classifier.classify(
        "Site is broken", "Getting a 500 error and the app keeps crashing on login."
    )
    assert result.category == "technical"
    assert result.confidence > 0.3


def test_falls_back_to_general_for_unmatched_text():
    classifier = HeuristicClassifier()
    result = classifier.classify("Quick question", "Just wanted to say thanks for the help!")
    assert result.category == "general"
    assert result.confidence == 0.3


def test_confidence_increases_with_more_keyword_matches():
    classifier = HeuristicClassifier()
    weak = classifier.classify("Question", "I have a question about my account.")
    strong = classifier.classify(
        "Locked out", "My password is wrong, account locked out, email address changed."
    )
    assert strong.category == "account"
    assert strong.confidence > weak.confidence


def test_confidence_never_exceeds_max():
    classifier = HeuristicClassifier()
    result = classifier.classify(
        "Billing issue",
        "invoice charge payment refund subscription price all wrong",
    )
    assert result.confidence <= 0.95
