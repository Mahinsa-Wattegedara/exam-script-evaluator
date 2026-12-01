"""Simple Factory for Module 4 feedback-generation strategies."""

from app.services.feedback.base import FeedbackGenerator
from app.services.feedback.template import TemplateFeedbackGenerator


def create_feedback_generator(mode: str) -> FeedbackGenerator:
    """Create a strategy; callers remain responsible for trusted eligibility."""
    if not isinstance(mode, str):
        raise ValueError("Feedback mode must be 'template' or 'llm'.")

    if mode == "template":
        return TemplateFeedbackGenerator()

    if mode == "llm":
        raise NotImplementedError(
            "LLM feedback generation is not implemented yet."
        )

    raise ValueError(
        "Unsupported feedback mode. Expected 'template' or 'llm'."
    )
