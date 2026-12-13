"""
Strategy interface (VisionOcrProvider) and provider-agnostic data contracts
for Module 1 handwritten OCR extraction.
"""
from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import httpx


@dataclass(frozen=True)
class OcrImageInput:
    """Normalized image input passed into any Vision OCR provider adapter."""

    mime_type: str
    base64_data: str
    label: str | None = None


@dataclass(frozen=True)
class OcrExtractionResult:
    """Normalized JSON extraction output returned by any Vision OCR provider adapter."""

    model_used: str
    parsed_json: dict[str, Any]


@runtime_checkable
class VisionOcrProvider(Protocol):
    """Strategy interface implemented by every OCR vendor adapter."""

    provider_name: str
    default_model: str

    async def extract_json(
        self,
        client: httpx.AsyncClient,
        prompt: str,
        images: list[OcrImageInput],
        thinking_level: str | None = None,
    ) -> OcrExtractionResult: ...


def resolve_env_var(name: str, default: str = "") -> str:
    """Reads config from process env first, falling back to backend/.env or frontend/.env."""
    val = os.getenv(name, "").strip()
    if val:
        return val
    base_dir = Path(__file__).resolve().parents[3]
    for env_path in (base_dir / ".env", base_dir.parent / "frontend" / ".env"):
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                stripped = line.strip()
                if stripped.startswith(f"{name}="):
                    return stripped.split("=", 1)[1].strip().strip('"').strip("'")
    return default


def parse_json_object_text(raw_text: str) -> dict[str, Any]:
    """Strips optional markdown code fences and parses a JSON object from model output."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.removeprefix("```json").removeprefix("```")
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]
        cleaned = cleaned.strip()
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise RuntimeError("Vision OCR model returned JSON that is not an object")
    return parsed
