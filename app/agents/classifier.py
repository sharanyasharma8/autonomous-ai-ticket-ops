"""
Classification interface.

`Classifier` is the seam between the orchestration graph and whatever
actually does classification. `HeuristicClassifier` is a deterministic
keyword-matching placeholder - NOT the OpenAI-based classifier from the
project roadmap. It exists so the classify -> route -> update-ticket
pipeline can be built and tested for real today, without an API key or
live network calls.

Swapping in a real classifier later means writing a new class that
satisfies this same Protocol (e.g. `OpenAIClassifier`) and changing one
line in app/agents/graph.py - nothing else in the pipeline should need
to change.
"""
from dataclasses import dataclass
from typing import Protocol


@dataclass
class ClassificationResult:
    category: str
    confidence: float  # 0.0-1.0


class Classifier(Protocol):
    def classify(self, title: str, description: str) -> ClassificationResult:
        ...


# Shared across classifier implementations (heuristic and LLM-based) so
# routing logic and category validation stay consistent regardless of
# which Classifier is active.
VALID_CATEGORIES = frozenset({"billing", "technical", "account", "general"})


class HeuristicClassifier:
    """
    Deterministic keyword-based placeholder classifier.

    Confidence is intentionally simplistic (fraction of category
    keywords found, floored at a base rate) - good enough to exercise
    routing logic, not a real signal of anything.
    """

    _CATEGORY_KEYWORDS: dict[str, list[str]] = {
        "billing": ["invoice", "charge", "payment", "refund", "subscription", "price"],
        "technical": ["error", "bug", "crash", "500", "login", "not working", "broken"],
        "account": ["password", "account", "locked out", "email address", "username"],
    }
    _FALLBACK_CATEGORY = "general"  # must be in VALID_CATEGORIES
    _BASE_CONFIDENCE = 0.3
    _MAX_CONFIDENCE = 0.95

    def classify(self, title: str, description: str) -> ClassificationResult:
        text = f"{title} {description}".lower()

        best_category = self._FALLBACK_CATEGORY
        best_score = 0

        for category, keywords in self._CATEGORY_KEYWORDS.items():
            matches = sum(1 for kw in keywords if kw in text)
            if matches > best_score:
                best_score = matches
                best_category = category

        if best_score == 0:
            return ClassificationResult(category=self._FALLBACK_CATEGORY, confidence=self._BASE_CONFIDENCE)

        keyword_count = len(self._CATEGORY_KEYWORDS[best_category])
        confidence = min(
            self._MAX_CONFIDENCE,
            self._BASE_CONFIDENCE + (best_score / keyword_count) * (self._MAX_CONFIDENCE - self._BASE_CONFIDENCE),
        )
        return ClassificationResult(category=best_category, confidence=round(confidence, 2))
