"""Common interface for Module 4 feedback-generation strategies."""

from abc import ABC, abstractmethod

from app.schemas.feedback import FeedbackDraft, FeedbackRequest


class FeedbackGenerator(ABC):
    """Provider-independent contract for generating feedback drafts."""

    @abstractmethod
    async def generate(
        self,
        request: FeedbackRequest,
    ) -> FeedbackDraft:
        """Generate a draft from input already deemed eligible by trusted code.

        A future calling service must establish eligibility with
        ``evaluate_feedback_input_eligibility`` and independent source checks.
        It must use one unchanged validated input snapshot for eligibility,
        backend fingerprinting, and generation; a caller-supplied fingerprint is
        not proof of trust. This interface does not authenticate callers or
        authorize real-data processing, approval, or release.
        """
        raise NotImplementedError
