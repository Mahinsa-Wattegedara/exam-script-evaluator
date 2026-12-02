"""Simple Factory for Module 4 feedback-generation strategies."""

from app.services.feedback.base import FeedbackGenerator
from app.services.feedback.llm import LLMFeedbackGenerator
from app.services.feedback.llm_client import FeedbackLLMClient
from app.services.feedback.template import TemplateFeedbackGenerator


def create_feedback_generator(
    mode: str, *, llm_client: FeedbackLLMClient | None = None
) -> FeedbackGenerator:
    """Create a strategy; callers remain responsible for trusted eligibility."""
    if not isinstance(mode, str):
        raise ValueError("Feedback mode must be 'template' or 'llm'.")

    if mode == "template":
        return TemplateFeedbackGenerator()
    if mode == "llm":
        if llm_client is None:
            raise ValueError("LLM mode requires an injected FeedbackLLMClient.")
        return LLMFeedbackGenerator(llm_client)

    raise ValueError("Unsupported feedback mode. Expected 'template' or 'llm'.")
