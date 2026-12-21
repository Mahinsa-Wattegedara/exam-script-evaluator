"""Shared transport for direct Gemini Developer API requests."""

from urllib.parse import quote

import httpx


async def generate_content(
    client: httpx.AsyncClient, api_key: str, model: str, payload: dict,
) -> httpx.Response:
    model_id = quote(model, safe="")
    return await client.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent",
        headers={"x-goog-api-key": api_key},
        json=payload,
    )


def candidate_text(response: dict) -> str:
    candidates = response.get("candidates") or []
    if not candidates:
        return ""
    parts = candidates[0].get("content", {}).get("parts", [])
    return "".join(part.get("text", "") for part in parts if not part.get("thought"))
