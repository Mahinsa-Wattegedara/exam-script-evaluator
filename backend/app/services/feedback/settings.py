"""Explicit server-side configuration for Module 4 feedback."""

from collections.abc import Mapping
from dataclasses import dataclass, field

from pydantic import SecretStr

from .llm_client import (
    GEMINI_BASE_URL,
    FeedbackLLMConfigurationError,
    validate_gemini_configuration,
)


DEFAULT_GEMINI_MODEL = "gemini-3-flash-preview"
DEFAULT_TIMEOUT_SECONDS = 30


@dataclass(frozen=True, slots=True)
class FeedbackSettings:
    """Validated settings. An llm selection describes future factory wiring."""

    mode: str
    provider: str
    base_url: str
    model: str
    timeout_seconds: float
    api_key: SecretStr | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if type(self.mode) is not str or self.mode not in ("template", "llm"):
            raise FeedbackLLMConfigurationError("Invalid feedback mode.")
        if type(self.provider) is not str or self.provider != "gemini":
            raise FeedbackLLMConfigurationError("Unsupported feedback provider.")
        if self.api_key is not None and not isinstance(self.api_key, SecretStr):
            raise FeedbackLLMConfigurationError("Invalid Gemini API key format.")

        key = self.api_key.get_secret_value() if self.api_key is not None else None
        validate_gemini_configuration(
            model=self.model, base_url=self.base_url, timeout_seconds=self.timeout_seconds, api_key=key
        )
        if self.mode == "llm" and key is None:
            raise FeedbackLLMConfigurationError("A Gemini API key is required for llm mode.")


def _provider_value(
    environ: Mapping[str, str], name: str, shared_name: str | None
) -> str | None:
    for variable in (name, shared_name):
        if variable is not None and variable in environ:
            value = environ[variable]
            if type(value) is not str:
                raise FeedbackLLMConfigurationError(f"Invalid setting for {name}.")
            return value
    return None


def _timeout_seconds(environ: Mapping[str, str]) -> float:
    value = environ.get("FEEDBACK_LLM_TIMEOUT_SECONDS", str(DEFAULT_TIMEOUT_SECONDS))
    if type(value) is str:
        try:
            return float(value)
        except ValueError:
            pass
    raise FeedbackLLMConfigurationError("Gemini timeout must be numeric.")


def load_feedback_settings(
    environ: Mapping[str, str], *, allow_shared_gemini_settings: bool = False
) -> FeedbackSettings:
    """Read only the supplied mapping and opt in to shared Gemini names explicitly.

    A supplied Module 4 value wins even if invalid. With shared names enabled,
    the corresponding Gemini value fills an absent override. The model defaults
    to the intended preview model. Template mode can run without a key.
    """
    model = _provider_value(
        environ, "FEEDBACK_LLM_MODEL", "GEMINI_MODEL" if allow_shared_gemini_settings else None
    )
    key = _provider_value(
        environ, "FEEDBACK_LLM_API_KEY", "GEMINI_API_KEY" if allow_shared_gemini_settings else None
    )
    return FeedbackSettings(
        mode=environ.get("FEEDBACK_MODE", "template"),
        provider=environ.get("FEEDBACK_LLM_PROVIDER", "gemini"),
        base_url=environ.get("FEEDBACK_LLM_BASE_URL", GEMINI_BASE_URL),
        model=DEFAULT_GEMINI_MODEL if model is None else model,
        timeout_seconds=_timeout_seconds(environ),
        api_key=None if key is None else SecretStr(key),
    )
