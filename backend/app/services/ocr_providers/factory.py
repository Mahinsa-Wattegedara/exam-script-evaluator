"""Factory selecting the active VisionOcrProvider adapter from OCR_PROVIDER."""
from app.services.ocr_providers.anthropic_adapter import AnthropicVisionAdapter
from app.services.ocr_providers.base import VisionOcrProvider, resolve_env_var
from app.services.ocr_providers.gemini_adapter import GeminiVisionAdapter
from app.services.ocr_providers.openai_adapter import OpenAiCompatibleVisionAdapter


def create_ocr_provider(provider_name: str | None = None) -> VisionOcrProvider:
    """
    Factory Pattern: instantiates the configured Vision OCR adapter based on
    OCR_PROVIDER (defaults to 'gemini' for backward compatibility).
    """
    selected = (provider_name or resolve_env_var("OCR_PROVIDER", "gemini")).strip().lower() or "gemini"

    if selected == "gemini":
        return GeminiVisionAdapter()
    if selected in ("anthropic", "claude"):
        return AnthropicVisionAdapter()
    if selected == "openai":
        return OpenAiCompatibleVisionAdapter(provider_name="openai")
    if selected == "openrouter":
        return OpenAiCompatibleVisionAdapter(
            provider_name="openrouter",
            default_base_url="https://openrouter.ai/api/v1",
        )
    if selected in ("ollama", "local"):
        return OpenAiCompatibleVisionAdapter(
            provider_name="ollama",
            default_base_url="http://127.0.0.1:11434/v1",
            default_model_fallback="ocria-1",
            require_api_key=False,
        )

    raise ValueError(
        f"Unsupported OCR_PROVIDER '{selected}'. Supported values: gemini, anthropic, openai, openrouter, ollama."
    )


def resolve_default_ocr_model_name() -> str:
    """Returns the active OCR provider's configured model name safely for error reporting."""
    try:
        return create_ocr_provider().default_model
    except Exception:
        return "unknown"
