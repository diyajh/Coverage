"""ASI:One LLM client. Language tasks ONLY (extraction/explanation); never routing, triage, cost or payments."""

from __future__ import annotations

from common.clients.http import request_json
from common.config import env

URL = "https://api.asi1.ai/v1/chat/completions"


def available() -> bool:
    return bool(env("ASI_ONE_API_KEY"))


async def complete(system: str, user: str, max_tokens: int = 200) -> str | None:
    """Return the model's text, or None (no key / API down). Callers must have a non-LLM fallback."""
    key = env("ASI_ONE_API_KEY")
    if not key:
        return None
    data = await request_json(
        "POST",
        URL,
        headers={"Authorization": f"Bearer {key}"},
        json={
            "model": env("ASI_ONE_MODEL", "asi1-mini"),
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0,
            "max_tokens": max_tokens,
        },
        timeout=20.0,
    )
    try:
        return data["choices"][0]["message"]["content"].strip() if data else None
    except (KeyError, IndexError, TypeError):
        return None
