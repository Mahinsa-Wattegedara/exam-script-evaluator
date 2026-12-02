"""Anthropic Claude Vision adapter implementing VisionOcrProvider."""
import asyncio
from typing import Any

import httpx

from app.services.ocr_providers.base import (
    OcrExtractionResult,
    OcrImageInput,
    parse_json_object_text,
    resolve_env_var,
)

DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-4-5"


class AnthropicVisionAdapter:
    """Translates ScriptX OCR requests into Anthropic Messages API payloads."""

    provider_name = "anthropic"

    def __init__(self, api_key: str | None = None, model: str | None = None) -> None:
        self._api_key = api_key if api_key is not None else resolve_env_var("ANTHROPIC_API_KEY", "")
        self.default_model = (
            model
            or resolve_env_var("ANTHROPIC_OCR_MODEL", "")
            or resolve_env_var("ANTHROPIC_MODEL", "")
            or DEFAULT_ANTHROPIC_MODEL
        )

    async def extract_json(
        self,
        client: httpx.AsyncClient,
        prompt: str,
        images: list[OcrImageInput],
        thinking_level: str | None = None,
    ) -> OcrExtractionResult:
        del thinking_level  # Anthropic Messages API handles deterministic OCR at temperature=0.0
        if not self._api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not configured in backend environment.")

        content: list[dict[str, Any]] = []
        for img in images:
            if img.label:
                content.append({"type": "text", "text": img.label})
            content.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": img.mime_type,
                        "data": img.base64_data,
                    },
                }
            )
        content.append({"type": "text", "text": prompt})

        resp = None
        for attempt in range(2):
            resp = await client.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": self._api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": self.default_model,
                    "max_tokens": 4096,
                    "temperature": 0.0,
                    "messages": [{"role": "user", "content": content}],
                },
            )
            if resp.status_code not in (503, 529) or attempt == 1:
                break
            await asyncio.sleep(1.0)

        if resp is None or resp.status_code != 200:
            code = resp.status_code if resp is not None else "NO_RESPONSE"
            detail = resp.text[:240] if resp is not None else "No response"
            raise RuntimeError(f"Vision OCR HTTP {code}: {detail}")

        data = resp.json()
        blocks = data.get("content", [])
        raw_text = "".join(
            str(b.get("text", ""))
            for b in blocks
            if isinstance(b, dict) and b.get("type") == "text"
        )
        if not raw_text.strip():
            raise RuntimeError("Empty response returned by Vision OCR model")

        return OcrExtractionResult(
            model_used=str(data.get("model") or self.default_model),
            parsed_json=parse_json_object_text(raw_text),
        )
