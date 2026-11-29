"""Swappable Module 1 Vision OCR providers using Strategy, Adapter, and Factory patterns."""
from app.services.ocr_providers.anthropic_adapter import AnthropicVisionAdapter, DEFAULT_ANTHROPIC_MODEL
from app.services.ocr_providers.base import (
    OcrExtractionResult,
    OcrImageInput,
    VisionOcrProvider,
    parse_json_object_text,
    resolve_env_var,
)
from app.services.ocr_providers.factory import create_ocr_provider, resolve_default_ocr_model_name
from app.services.ocr_providers.gemini_adapter import DEFAULT_GEMINI_MODEL, GeminiVisionAdapter
from app.services.ocr_providers.openai_adapter import DEFAULT_OPENAI_MODEL, OpenAiCompatibleVisionAdapter

__all__ = [
    "AnthropicVisionAdapter",
    "DEFAULT_ANTHROPIC_MODEL",
    "DEFAULT_GEMINI_MODEL",
    "DEFAULT_OPENAI_MODEL",
    "GeminiVisionAdapter",
    "OcrExtractionResult",
    "OcrImageInput",
    "OpenAiCompatibleVisionAdapter",
    "VisionOcrProvider",
    "create_ocr_provider",
    "parse_json_object_text",
    "resolve_default_ocr_model_name",
    "resolve_env_var",
]
