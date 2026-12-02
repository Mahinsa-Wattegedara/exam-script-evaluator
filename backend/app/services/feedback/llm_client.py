"""Transport boundary for Module 4 feedback generation."""

from abc import ABC, abstractmethod
import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import format_datetime, parsedate_to_datetime
from enum import Enum
import json
import math
import re

import httpx


GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
MAX_TIMEOUT_SECONDS = 120

MAX_RESPONSE_BYTES = 256 * 1024
MAX_GENERATED_TEXT_BYTES = 32 * 1024
STRUCTURED_MAX_OUTPUT_TOKENS = 8192
MAX_ADDITIONAL_RETRIES = 1
DEFAULT_RETRY_DELAY_SECONDS = 0.25
MAX_RETRY_DELAY_SECONDS = 2.0
MIN_RETRY_BUDGET_SECONDS = 0.25
_RETRYABLE_STATUSES = {429, 500, 502, 503, 504}
_MODEL_ID = re.compile(r"gemini-[a-z0-9]+(?:[.-][a-z0-9]+)*")
_HEADER_VALUE = re.compile(r"[!-~]+")
_TEXT_PART_FIELDS = {"text", "thought", "thoughtSignature", "partMetadata"}


class FeedbackLLMFailureCategory(str, Enum):
    CONFIGURATION_ERROR = "configuration_error"
    CONNECTION_TIMEOUT = "connection_timeout"
    CONNECTION_ERROR = "connection_error"
    POOL_TIMEOUT = "pool_timeout"
    READ_TIMEOUT = "read_timeout"
    WRITE_TIMEOUT = "write_timeout"
    TRANSPORT_ERROR = "transport_error"
    HTTP_ERROR = "http_error"
    DEADLINE_EXCEEDED = "deadline_exceeded"
    INVALID_RESPONSE = "invalid_response"
    RESPONSE_TOO_LARGE = "response_too_large"


class FeedbackLLMClientError(Exception):
    """Base for expected provider-client failures with safe public messages."""


class FeedbackLLMConfigurationError(FeedbackLLMClientError):
    """Invalid server configuration or caller-supplied input."""

    category = FeedbackLLMFailureCategory.CONFIGURATION_ERROR


class FeedbackLLMRequestError(FeedbackLLMClientError):
    """Sanitized HTTP status or a fixed transport/deadline category."""

    def __init__(
        self,
        status_code: int | None = None,
        *,
        category: FeedbackLLMFailureCategory = FeedbackLLMFailureCategory.TRANSPORT_ERROR,
    ) -> None:
        self.status_code = status_code if type(status_code) is int and 100 <= status_code <= 599 else None
        self.category = FeedbackLLMFailureCategory.TRANSPORT_ERROR
        message = "Gemini request failed in transport."
        if self.status_code is not None:
            self.category = FeedbackLLMFailureCategory.HTTP_ERROR
            message = f"Gemini returned HTTP {self.status_code}."
        elif isinstance(category, FeedbackLLMFailureCategory):
            self.category = category
            if category is FeedbackLLMFailureCategory.DEADLINE_EXCEEDED:
                message = "Gemini generation deadline exceeded."
        super().__init__(message)


class FeedbackLLMResponseError(FeedbackLLMClientError):
    """Gemini did not return a usable response."""

    category = FeedbackLLMFailureCategory.INVALID_RESPONSE


class FeedbackLLMResponseTooLargeError(FeedbackLLMResponseError):
    """A provider response or extracted text exceeded its local byte budget."""

    category = FeedbackLLMFailureCategory.RESPONSE_TOO_LARGE

    def __init__(self) -> None:
        super().__init__("Provider output exceeded its byte limit.")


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
        "maxOutputTokens": STRUCTURED_MAX_OUTPUT_TOKENS,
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


def _response_content_length(response: httpx.Response) -> int | None:
    encodings = response.headers.get_list("content-encoding")
    if encodings and [value.strip().lower() for value in encodings] != ["identity"]:
        raise FeedbackLLMResponseError("Gemini returned an unsupported content encoding.")

    lengths = response.headers.get_list("content-length")
    if not lengths:
        return None
    value = lengths[0].strip(" \t")
    if len(lengths) != 1 or not value.isascii() or not value.isdecimal():
        raise FeedbackLLMResponseError("Gemini returned an invalid Content-Length.")
    digits = value.lstrip("0") or "0"
    limit = str(MAX_RESPONSE_BYTES)
    if len(digits) > len(limit) or (len(digits) == len(limit) and digits > limit):
        raise FeedbackLLMResponseTooLargeError()
    return int(digits)


async def _read_response_body(response: httpx.Response) -> bytes | bytearray:
    declared_length = _response_content_length(response)
    if response.is_stream_consumed:
        # Some MockTransport responses already contain their complete body.
        body = response.content
        if len(body) > MAX_RESPONSE_BYTES:
            raise FeedbackLLMResponseTooLargeError()
    else:
        body = bytearray()
        async for chunk in response.aiter_raw():
            if len(chunk) > MAX_RESPONSE_BYTES - len(body):
                raise FeedbackLLMResponseTooLargeError()
            body.extend(chunk)

    if declared_length is not None and len(body) != declared_length:
        raise FeedbackLLMResponseError("Gemini response length did not match Content-Length.")
    return body


def _unique_outer_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key.")
        result[key] = value
    return result


def _finite_outer_float(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("Non-finite JSON number.")
    return value


def _read_json(body: bytes | bytearray) -> object:
    try:
        payload = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=_unique_outer_object,
            parse_constant=_reject_json_constant,
            parse_float=_finite_outer_float,
        )
        pending = [payload]
        while pending:
            item = pending.pop()
            if isinstance(item, str):
                item.encode("utf-8")
            elif isinstance(item, dict):
                pending.extend(item)
                pending.extend(item.values())
            elif isinstance(item, list):
                pending.extend(item)
        return payload
    except (ValueError, RecursionError):
        pass
    raise FeedbackLLMResponseError("Gemini returned invalid JSON.")


def _generated_text_size(value: str, remaining: int) -> int:
    """Measure UTF-8 bytes within a budget, rejecting large text before encoding."""
    if len(value) > remaining:
        raise FeedbackLLMResponseTooLargeError()
    size = len(value.encode("utf-8"))
    if size > remaining:
        raise FeedbackLLMResponseTooLargeError()
    return size


def _response_text(body: bytes | bytearray) -> str:
    error = "Gemini did not return complete final text for one candidate."
    payload = _read_json(body)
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
    remaining = MAX_GENERATED_TEXT_BYTES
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
        remaining -= _generated_text_size(part["text"], remaining)
        text_parts.append(part["text"])

    text = "".join(text_parts)
    if not text.strip():
        raise FeedbackLLMResponseError(error)
    return text


_TRANSPORT_CATEGORIES = (
    (httpx.ConnectTimeout, FeedbackLLMFailureCategory.CONNECTION_TIMEOUT),
    (httpx.PoolTimeout, FeedbackLLMFailureCategory.POOL_TIMEOUT),
    (httpx.ReadTimeout, FeedbackLLMFailureCategory.READ_TIMEOUT),
    (httpx.WriteTimeout, FeedbackLLMFailureCategory.WRITE_TIMEOUT),
    (httpx.ConnectError, FeedbackLLMFailureCategory.CONNECTION_ERROR),
)
_RETRYABLE_TRANSPORT = {
    FeedbackLLMFailureCategory.CONNECTION_TIMEOUT,
    FeedbackLLMFailureCategory.POOL_TIMEOUT,
}


def _transport_failure(error: httpx.RequestError) -> FeedbackLLMRequestError:
    for error_type, category in _TRANSPORT_CATEGORIES:
        if isinstance(error, error_type):
            return FeedbackLLMRequestError(category=category)
    return FeedbackLLMRequestError()


def _retry_delay(headers: httpx.Headers) -> float | None:
    values = headers.get_list("retry-after")
    if not values:
        return DEFAULT_RETRY_DELAY_SECONDS
    if len(values) != 1:
        return None

    value = values[0].strip(" \t")
    if value.isascii() and value.isdecimal() and len(value) <= 10:
        seconds = float(int(value))
    elif len(value) == 29:
        try:
            date = parsedate_to_datetime(value)
            if format_datetime(date, usegmt=True) != value:
                return None
            seconds = (date - datetime.now(timezone.utc)).total_seconds()
        except (ValueError, TypeError, OverflowError):
            return None
    else:
        return None

    delay = max(DEFAULT_RETRY_DELAY_SECONDS, seconds)
    return delay if delay <= MAX_RETRY_DELAY_SECONDS else None


@dataclass(frozen=True)
class _AttemptFailure:
    error: FeedbackLLMRequestError
    retry_delay: float | None = None


def _check_deadline(deadline: float) -> None:
    if asyncio.get_running_loop().time() >= deadline:
        raise FeedbackLLMRequestError(category=FeedbackLLMFailureCategory.DEADLINE_EXCEEDED)


class GeminiFeedbackClient(FeedbackLLMClient):
    """Non-streaming, text-only adapter for the Gemini Developer API.

    The caller owns the injected client. Use a dedicated server-side AsyncClient
    with trust_env=False, normal TLS verification, and trusted transport.
    Use zero transport retries. Avoid unauthorized proxies, custom auth and
    hooks or wire logging that can expose credentials or task data.

    One cooperative deadline covers all attempts and cleanup. The raw identity
    body limit bounds this adapter's accumulation, not injected transport
    allocations. Synchronous parsing and cooperative cleanup can run past the
    deadline before control returns. An opted-in retry can duplicate provider
    work or charges.
    """

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        model: str,
        api_key: str,
        base_url: str,
        timeout_seconds: float,
        max_retries: int = 0,
    ) -> None:
        validate_gemini_configuration(
            model=model, base_url=base_url, timeout_seconds=timeout_seconds, api_key=api_key
        )
        if api_key is None:
            raise FeedbackLLMConfigurationError("A Gemini API key is required.")
        if type(max_retries) is not int or not 0 <= max_retries <= MAX_ADDITIONAL_RETRIES:
            raise FeedbackLLMConfigurationError("Gemini max_retries must be 0 or 1.")
        self._max_retries = max_retries
        self._timeout_seconds = timeout_seconds
        self._http_client = http_client
        self._url = f"{base_url}/models/{model}:generateContent"
        self._api_key = api_key
        self._timeout = httpx.Timeout(timeout_seconds)

    async def _read_attempt(
        self, response: httpx.Response, *, may_retry: bool
    ) -> bytes | bytearray | _AttemptFailure:
        cancelled = False
        try:
            if response.is_success:
                return await _read_response_body(response)
            error = FeedbackLLMRequestError(response.status_code)
            delay = None
            if may_retry and error.status_code in _RETRYABLE_STATUSES:
                delay = _retry_delay(response.headers)
            return _AttemptFailure(error, delay)
        except asyncio.CancelledError:
            cancelled = True
            raise
        finally:
            try:
                await response.aclose()
            except httpx.RequestError:
                if not cancelled:
                    raise

    async def _attempt(self, body: bytes, *, may_retry: bool) -> bytes | bytearray | _AttemptFailure:
        request = httpx.Request(
            "POST",
            self._url,
            headers={
                "x-goog-api-key": self._api_key,
                "Content-Type": "application/json",
                "Accept-Encoding": "identity",
            },
            content=body,
            extensions={"timeout": self._timeout.as_dict()},
        )
        try:
            response = await self._http_client.send(
                request, auth=None, follow_redirects=False, stream=True
            )
        except httpx.RequestError as exc:
            error = _transport_failure(exc)
            delay = DEFAULT_RETRY_DELAY_SECONDS if may_retry and error.category in _RETRYABLE_TRANSPORT else None
            return _AttemptFailure(error, delay)

        try:
            return await self._read_attempt(response, may_retry=may_retry)
        except httpx.RequestError as exc:
            # Once headers arrived, retrying could duplicate an already-processed POST.
            return _AttemptFailure(_transport_failure(exc))

    async def generate(
        self,
        system_instructions: str,
        data: dict[str, object],
        *,
        response_json_schema: dict[str, object] | None = None,
    ) -> str:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._timeout_seconds
        timer = asyncio.timeout_at(deadline)
        try:
            async with timer:
                body = _request_body(
                    system_instructions, data, response_json_schema=response_json_schema
                )
                _check_deadline(deadline)

                outcome = await self._attempt(body, may_retry=self._max_retries == 1)
                _check_deadline(deadline)
                if isinstance(outcome, _AttemptFailure) and outcome.retry_delay is not None:
                    delay = outcome.retry_delay
                    if deadline - loop.time() < delay + MIN_RETRY_BUDGET_SECONDS:
                        raise outcome.error
                    await asyncio.sleep(delay)
                    _check_deadline(deadline)
                    if deadline - loop.time() < MIN_RETRY_BUDGET_SECONDS:
                        raise outcome.error
                    outcome = await self._attempt(body, may_retry=False)
                    _check_deadline(deadline)

                if isinstance(outcome, _AttemptFailure):
                    raise outcome.error
                text = _response_text(outcome)
                _check_deadline(deadline)
                return text
        except TimeoutError as exc:
            if not timer.expired() or not isinstance(exc.__cause__, asyncio.CancelledError):
                raise
        raise FeedbackLLMRequestError(category=FeedbackLLMFailureCategory.DEADLINE_EXCEEDED)
