"""Provider strategy and factory for the independent evaluators."""

from dataclasses import dataclass
from typing import Protocol

import httpx

from app.schemas.evaluation import EvaluatorRole, FailureReason, ModelAttempt
from app.services.gemini_api import candidate_text, generate_content
from app.services.ocr_providers.base import resolve_env_var


@dataclass(frozen=True)
class ModelReply:
    content: str | None
    attempt: ModelAttempt


class EvaluationProvider(Protocol):
    generation_settings: dict[str, str | int]

    async def complete(self, role: EvaluatorRole, system: str, data: str) -> ModelReply: ...


class GeminiEvaluationProvider:
    generation_settings: dict[str, str | int] = {
        "temperature": 0, "maxOutputTokens": 8192, "responseMimeType": "application/json",
    }

    def __init__(self, client: httpx.AsyncClient, api_key: str, models: dict[EvaluatorRole, str]):
        self.client = client
        self.api_key = api_key
        self.models = models

    async def complete(self, role: EvaluatorRole, system: str, data: str) -> ModelReply:
        model = self.models[role]
        try:
            response = await generate_content(self.client, self.api_key, model, {
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": data}]}],
                "generationConfig": self.generation_settings,
            })
        except httpx.TransportError:
            return self._failure(model, "MODEL_UNAVAILABLE")
        if response.status_code in (408, 429) or response.status_code >= 500:
            return self._failure(model, "MODEL_UNAVAILABLE")
        if response.status_code != 200:
            return self._failure(model, "MODEL_REQUEST_REJECTED")

        try:
            body = response.json()
            usage = body.get("usageMetadata") or {}
            candidates = usage.get("candidatesTokenCount")
            thoughts = usage.get("thoughtsTokenCount")
            output_tokens = (candidates or 0) + (thoughts or 0) if candidates is not None or thoughts is not None else None
            attempt = ModelAttempt(
                model_id=body.get("modelVersion") or model,
                input_tokens=usage.get("promptTokenCount"),
                output_tokens=output_tokens,
            )
        except (AttributeError, TypeError, ValueError):
            return self._failure(model, "INVALID_JUDGMENT")
        try:
            content = candidate_text(body)
        except (AttributeError, TypeError):
            content = None
        return ModelReply(content, attempt)

    @staticmethod
    def _failure(model: str, reason: FailureReason) -> ModelReply:
        return ModelReply(None, ModelAttempt(
            model_id=model, input_tokens=None, output_tokens=None, failure_reason=reason,
        ))


def create_evaluation_provider(client: httpx.AsyncClient) -> EvaluationProvider:
    provider = resolve_env_var("EVALUATOR_PROVIDER", "gemini").lower()
    if provider != "gemini":
        raise ValueError(f"Unsupported EVALUATOR_PROVIDER '{provider}'. Supported value: gemini.")

    api_key = resolve_env_var("GEMINI_API_KEY")
    if not api_key:
        raise ValueError("Configure GEMINI_API_KEY on the backend.")
    shared_model = resolve_env_var("EVALUATOR_MODEL")
    models: dict[EvaluatorRole, str] = {
        "A": resolve_env_var("EVALUATOR_A_MODEL") or shared_model or "gemini-3.5-flash-lite",
        "B": resolve_env_var("EVALUATOR_B_MODEL") or shared_model or "gemini-3.8-flash",
    }
    return GeminiEvaluationProvider(client, api_key, models)
