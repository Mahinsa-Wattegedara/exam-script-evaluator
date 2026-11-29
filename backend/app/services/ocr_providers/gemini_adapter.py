"""Google Gemini Vision adapter implementing VisionOcrProvider."""
import asyncio
from typing import Any

import httpx

from app.services.ocr_providers.base import (
    OcrExtractionResult,
    OcrImageInput,
    parse_json_object_text,
    resolve_env_var,
)

DEFAULT_GEMINI_MODEL = "gemini-3-flash-preview"


class GeminiVisionAdapter:
    """Translates ScriptX OCR requests into Google Gemini generateContent payloads."""

    provider_name = "gemini"

    def __init__(self, api_key: str | None = None, model: str | None = None) -> None:
        self._api_key = api_key if api_key is not None else resolve_env_var("GEMINI_API_KEY", "")
        self.default_model = (
            model
            or resolve_env_var("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
            or DEFAULT_GEMINI_MODEL
        )

    async def extract_parts_json(
        self,
        client: httpx.AsyncClient,
        parts: list[dict[str, Any]],
        thinking_level: str | None = None,
    ) -> OcrExtractionResult:
        """Calls Gemini generateContent deterministically with retry/fallback on 503/429."""
        if not self._api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured in backend environment.")

        candidate_models = [self.default_model] + [
            m
            for m in (
                "gemini-3-flash-preview",
                "gemini-3.5-flash",
                "gemini-3.1-flash-lite-preview",
                "gemini-flash-latest",
            )
            if m != self.default_model
        ]

        resp = None
        active_model = self.default_model
        for idx_m, cand in enumerate(candidate_models):
            active_model = cand
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{cand}:generateContent?key={self._api_key}"
            gen_config: dict[str, Any] = {"temperature": 0.0, "topK": 1, "seed": 42}
            if cand.startswith("gemini-"):
                gen_config["responseMimeType"] = "application/json"
            if thinking_level and cand.startswith("gemini-3"):
                gen_config["thinkingConfig"] = {"thinkingLevel": thinking_level}

            attempts = 2 if idx_m == 0 else 1
            for attempt in range(attempts):
                resp = await client.post(
                    url,
                    json={"contents": [{"parts": parts}], "generationConfig": gen_config},
                )
                if resp.status_code != 503:
                    break
                if attempt < attempts - 1:
                    await asyncio.sleep(1.5)

            if resp is not None and resp.status_code == 200:
                break
            if resp is None or resp.status_code not in (429, 503):
                break

        if resp is None or resp.status_code != 200:
            code = resp.status_code if resp is not None else "NO_RESPONSE"
            detail = resp.text[:240] if resp is not None else "No response"
            raise RuntimeError(f"Vision OCR HTTP {code}: {detail}")

        data = resp.json()
        raw_json_text = (
            data.get("candidates", [{}])[0]
            .get("content", {})
            .get("parts", [{}])[0]
            .get("text", "")
        )
        if not raw_json_text:
            raise RuntimeError("Empty response returned by Vision OCR model")

        return OcrExtractionResult(
            model_used=active_model,
            parsed_json=parse_json_object_text(raw_json_text),
        )

    async def extract_json(
        self,
        client: httpx.AsyncClient,
        prompt: str,
        images: list[OcrImageInput],
        thinking_level: str | None = None,
    ) -> OcrExtractionResult:
        parts: list[dict[str, Any]] = [{"text": prompt}]
        for img in images:
            if img.label:
                parts.append({"text": img.label})
            parts.append({"inlineData": {"mimeType": img.mime_type, "data": img.base64_data}})
        return await self.extract_parts_json(client, parts, thinking_level=thinking_level)
