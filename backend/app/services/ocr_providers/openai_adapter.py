"""OpenAI / OpenRouter / Local Ollama Vision adapter implementing VisionOcrProvider."""
from typing import Any

import httpx

from app.services.ocr_providers.base import (
    OcrExtractionResult,
    OcrImageInput,
    parse_json_object_text,
    resolve_env_var,
)

DEFAULT_OPENAI_MODEL = "gpt-4o-mini"


class OpenAiCompatibleVisionAdapter:
    """Translates ScriptX OCR requests into OpenAI-compatible Chat Completions payloads."""

    def __init__(
        self,
        provider_name: str = "openai",
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        default_base_url: str = "https://api.openai.com/v1",
        default_model_fallback: str = DEFAULT_OPENAI_MODEL,
        require_api_key: bool = True,
    ) -> None:
        self.provider_name = provider_name
        self._require_api_key = require_api_key
        if api_key is not None:
            self._api_key = api_key
        elif provider_name == "openrouter":
            self._api_key = resolve_env_var("OPENROUTER_API_KEY", "") or resolve_env_var("OPENAI_OCR_API_KEY", "")
        else:
            self._api_key = resolve_env_var("OPENAI_OCR_API_KEY", "") or resolve_env_var("OPENAI_API_KEY", "")

        resolved_base = base_url or resolve_env_var("OPENAI_OCR_BASE_URL", "") or default_base_url
        self._base_url = resolved_base.rstrip("/")
        self.default_model = (
            model
            or resolve_env_var("OPENAI_OCR_MODEL", "")
            or default_model_fallback
        )

    async def extract_json(
        self,
        client: httpx.AsyncClient,
        prompt: str,
        images: list[OcrImageInput],
        thinking_level: str | None = None,
    ) -> OcrExtractionResult:
        del thinking_level
        if self._require_api_key and not self._api_key:
            raise RuntimeError(f"API key for OCR provider '{self.provider_name}' is not configured in backend environment.")

        content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        for img in images:
            if img.label:
                content.append({"type": "text", "text": img.label})
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{img.mime_type};base64,{img.base64_data}"},
                }
            )

        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        resp = await client.post(
            f"{self._base_url}/chat/completions",
            headers=headers,
            json={
                "model": self.default_model,
                "temperature": 0.0,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "user", "content": content}],
            },
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Vision OCR HTTP {resp.status_code}: {resp.text[:240]}")

        data = resp.json()
        raw_text = str(data.get("choices", [{}])[0].get("message", {}).get("content", ""))
        if not raw_text.strip():
            raise RuntimeError("Empty response returned by Vision OCR model")

        return OcrExtractionResult(
            model_used=str(data.get("model") or self.default_model),
            parsed_json=parse_json_object_text(raw_text),
        )
