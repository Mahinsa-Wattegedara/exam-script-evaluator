"""Transport boundary for Module 4 feedback generation."""

from abc import ABC, abstractmethod
import json
import math
import re

import httpx


GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
MAX_TIMEOUT_SECONDS = 120
_MODEL_ID = re.compile(r"gemini-[a-z0-9]+(?:[.-][a-z0-9]+)*")
_HEADER_VALUE = re.compile(r"[!-~]+")
_TEXT_PART_FIELDS = {"text", "thought", "thoughtSignature", "partMetadata"}


class FeedbackLLMClientError(Exception):
    """Base for expected provider-client failures with safe public messages."""


class FeedbackLLMConfigurationError(FeedbackLLMClientError):
    """Invalid server configuration or caller-supplied input."""


class FeedbackLLMRequestError(FeedbackLLMClientError):
    """HTTP or transport failure, with a status only when one was received."""

    def __init__(self, status_code: int | None = None) -> None:
        self.status_code = status_code
        message = "Gemini request failed in transport."
        if status_code is not None:
            message = f"Gemini returned HTTP {status_code}."
        super().__init__(message)


class FeedbackLLMResponseError(FeedbackLLMClientError):
    """Gemini did not return a complete single-candidate text response."""


class FeedbackLLMClient(ABC):
    """Send trusted instructions and selected JSON data and return raw text."""

    @abstractmethod
    async def generate(
        self,
        system_instructions: str,
        data: dict[str, object],
        *,
        response_json_schema: dict[str, object] | None = None,
    ) -> str:
        """Callers must first verify authorization, eligibility and data minimization.

        Structured calls pass an optional trusted application schema. Older
        subclasses must accept this keyword before serving structured calls.
        """
        raise NotImplementedError


def validate_gemini_configuration(
    *, model: str, base_url: str, timeout_seconds: float, api_key: str | None
) -> None:
    """Apply the same configuration rules at loading and client construction."""
    if type(model) is not str or _MODEL_ID.fullmatch(model) is None:
        raise FeedbackLLMConfigurationError("Invalid Gemini model identifier.")
    if type(base_url) is not str or base_url != GEMINI_BASE_URL:
        raise FeedbackLLMConfigurationError("Invalid Gemini API endpoint.")
    if (
        type(timeout_seconds) not in (int, float)
        or not 0 < timeout_seconds <= MAX_TIMEOUT_SECONDS
    ):
        raise FeedbackLLMConfigurationError(
            f"Gemini timeout must be greater than zero and at most {MAX_TIMEOUT_SECONDS} seconds."
        )
    if api_key is not None and (
        type(api_key) is not str or _HEADER_VALUE.fullmatch(api_key) is None
    ):
        raise FeedbackLLMConfigurationError("Invalid Gemini API key format.")


def _is_json_value(value: object) -> bool:
    value_type = type(value)
    if value is None or value_type in (str, bool, int):
        return True
    if value_type is float:
        return math.isfinite(value)
    if value_type is list:
        return all(_is_json_value(item) for item in value)
    if value_type is dict:
        return all(type(key) is str and _is_json_value(item) for key, item in value.items())
    return False


def _structured_generation_config(schema: dict[str, object]) -> dict[str, object]:
    """Validate the trusted object-schema envelope before serializing the request."""
    message = "Expected a JSON-compatible response schema with named object properties."
    if type(schema) is not dict or schema.get("type") != "object" or not _is_json_value(schema):
        raise FeedbackLLMConfigurationError(message)
    properties = schema.get("properties")
    if type(properties) is not dict or not properties or any(
        type(spec) is not dict for spec in properties.values()
    ):
        raise FeedbackLLMConfigurationError(message)
    required = schema.get("required", [])
    if type(required) is not list or any(
        type(name) is not str or name not in properties for name in required
    ) or len(required) != len(set(required)):
        raise FeedbackLLMConfigurationError(message)
    return {
        "responseFormat": {
            "text": {"mimeType": "APPLICATION_JSON", "schema": schema},
        },
    }


def _request_body(
    system_instructions: str,
    data: dict[str, object],
    *,
    response_json_schema: dict[str, object] | None = None,
) -> bytes:
    if type(system_instructions) is not str or not system_instructions.strip():
        raise FeedbackLLMConfigurationError("Nonempty system instructions are required.")
    try:
        if type(data) is dict and _is_json_value(data):
            task_data = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            body = {
                "systemInstruction": {"parts": [{"text": system_instructions}]},
                "contents": [{"role": "user", "parts": [{"text": task_data}]}],
            }
            if response_json_schema is not None:
                body["generationConfig"] = _structured_generation_config(response_json_schema)
            return json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        pass
    if response_json_schema is not None:
        raise FeedbackLLMConfigurationError(
            "Task data, instructions and response schema must be valid UTF-8 JSON input."
        )
    raise FeedbackLLMConfigurationError("Task data and instructions must be valid UTF-8 JSON input.")


def _reject_json_constant(_: str) -> None:
    raise ValueError("Invalid JSON constant.")


def _read_json(response: httpx.Response) -> object:
    try:
        return response.json(parse_constant=_reject_json_constant)
    except (ValueError, RecursionError):
        pass
    raise FeedbackLLMResponseError("Gemini returned invalid JSON.")


def _response_text(response: httpx.Response) -> str:
    error = "Gemini did not return complete final text for one candidate."
    payload = _read_json(response)
    if not isinstance(payload, dict) or "error" in payload:
        raise FeedbackLLMResponseError(error)

    prompt_feedback = payload.get("promptFeedback", {})
    if not isinstance(prompt_feedback, dict) or prompt_feedback.get(
        "blockReason", "BLOCK_REASON_UNSPECIFIED"
    ) != "BLOCK_REASON_UNSPECIFIED":
        raise FeedbackLLMResponseError(error)

    candidates = payload.get("candidates")
    if not isinstance(candidates, list) or len(candidates) != 1:
        raise FeedbackLLMResponseError(error)
    candidate = candidates[0]
    if not isinstance(candidate, dict) or candidate.get("finishReason") != "STOP":
        raise FeedbackLLMResponseError(error)

    for feedback in (prompt_feedback, candidate):
        ratings = feedback.get("safetyRatings", [])
        if not isinstance(ratings, list) or any(
            not isinstance(rating, dict) or rating.get("blocked", False) is not False
            for rating in ratings
        ):
            raise FeedbackLLMResponseError(error)
    content = candidate.get("content")
    if not isinstance(content, dict) or content.get("role", "model") != "model":
        raise FeedbackLLMResponseError(error)
    parts = content.get("parts")
    if not isinstance(parts, list):
        raise FeedbackLLMResponseError(error)

    text_parts = []
    for part in parts:
        if not isinstance(part, dict) or part.keys() - _TEXT_PART_FIELDS:
            raise FeedbackLLMResponseError(error)
        thought = part.get("thought", False)
        if type(thought) is not bool:
            raise FeedbackLLMResponseError(error)
        if thought or ("text" not in part and isinstance(part.get("thoughtSignature"), str)):
            continue
        if not isinstance(part.get("text"), str):
            raise FeedbackLLMResponseError(error)
        text_parts.append(part["text"])

    text = "".join(text_parts)
    if not text.strip():
        raise FeedbackLLMResponseError(error)
    try:
        text.encode("utf-8")
    except UnicodeError:
        pass
    else:
        return text
    raise FeedbackLLMResponseError(error)


class GeminiFeedbackClient(FeedbackLLMClient):
    """Non-streaming, text-only adapter for the Gemini Developer API.

    The caller owns the injected client. Use a dedicated server-side AsyncClient
    with trust_env=False, normal TLS verification, and trusted transport.
    Avoid proxies, custom auth and hooks that can inspect or redirect requests.
    """

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        model: str,
        api_key: str,
        base_url: str,
        timeout_seconds: float,
    ) -> None:
        validate_gemini_configuration(
            model=model, base_url=base_url, timeout_seconds=timeout_seconds, api_key=api_key
        )
        if api_key is None:
            raise FeedbackLLMConfigurationError("A Gemini API key is required.")
        self._http_client = http_client
        self._url = f"{base_url}/models/{model}:generateContent"
        self._api_key = api_key
        self._timeout = httpx.Timeout(timeout_seconds)

    async def generate(
        self,
        system_instructions: str,
        data: dict[str, object],
        *,
        response_json_schema: dict[str, object] | None = None,
    ) -> str:
        body = _request_body(
            system_instructions, data, response_json_schema=response_json_schema
        )
        request = httpx.Request(
            "POST",
            self._url,
            headers={"x-goog-api-key": self._api_key, "Content-Type": "application/json"},
            content=body,
            extensions={"timeout": self._timeout.as_dict()},
        )
        try:
            response = await self._http_client.send(request, auth=None, follow_redirects=False)
        except httpx.RequestError:
            pass
        else:
            if response.is_success:
                return _response_text(response)
            status = response.status_code
            raise FeedbackLLMRequestError(status if 100 <= status <= 599 else None)
        raise FeedbackLLMRequestError()
