from __future__ import annotations

import json
import logging
import re
from typing import Any

from jobpilot.db.models import LlmUsage
from jobpilot.db.session import get_session
from jobpilot.llm.providers import PROVIDER_CHAT_FN, ChatCompletionResult
from jobpilot.llm.quota import PROVIDER_ORDER, get_quota_tracker
from jobpilot.settings import get_settings

logger = logging.getLogger(__name__)

_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```\s*$", re.DOTALL | re.IGNORECASE)


_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def _extract_json_object(text: str) -> str:
    """Return the outermost {...} block (models sometimes add prose around JSON)."""
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        return text[start : end + 1]
    return text


def strip_markdown_json(text: str) -> str:
    text = _THINK_RE.sub("", text or "").strip()
    match = _FENCE_RE.match(text)
    if match:
        return match.group(1).strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return text


def _provider_configured(provider: str) -> bool:
    settings = get_settings()
    if provider == "groq":
        return bool(settings.groq_api_key)
    if provider == "gemini":
        return bool(settings.google_api_key)
    if provider == "openrouter":
        return bool(settings.openrouter_api_key)
    if provider == "ollama":
        return True
    return False


def _record_usage(
    *,
    provider: str,
    model: str,
    purpose: str,
    prompt_tokens: int,
    completion_tokens: int,
    success: bool,
    error: str = "",
) -> None:
    tracker = get_quota_tracker()
    with get_session() as session:
        session.add(
            LlmUsage(
                provider=provider,
                model=model,
                purpose=purpose,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                success=success,
                error=error,
            )
        )
        session.commit()
    if success:
        tracker.record_call(provider)


class LLMRouter:
    def chat(self, messages: list[dict[str, str]], purpose: str = "") -> ChatCompletionResult:
        tracker = get_quota_tracker()
        errors: list[str] = []

        for provider in PROVIDER_ORDER:
            if not tracker.has_quota(provider):
                errors.append(f"{provider}: daily quota exhausted")
                continue
            if not _provider_configured(provider):
                errors.append(f"{provider}: not configured")
                continue
            chat_fn = PROVIDER_CHAT_FN[provider]
            try:
                result = chat_fn(messages)
                _record_usage(
                    provider=result.provider,
                    model=result.model,
                    purpose=purpose,
                    prompt_tokens=result.prompt_tokens,
                    completion_tokens=result.completion_tokens,
                    success=True,
                )
                return result
            except Exception as exc:
                msg = f"{provider}: {exc}"
                errors.append(msg)
                logger.warning("LLM provider failed (%s): %s", purpose or "chat", msg)
                _record_usage(
                    provider=provider,
                    model="",
                    purpose=purpose,
                    prompt_tokens=0,
                    completion_tokens=0,
                    success=False,
                    error=str(exc)[:500],
                )

        raise RuntimeError("All LLM providers failed: " + "; ".join(errors))


_default_router: LLMRouter | None = None


def get_router() -> LLMRouter:
    global _default_router
    if _default_router is None:
        _default_router = LLMRouter()
    return _default_router


def chat_json(
    messages: list[dict[str, str]],
    schema_hint: str = "",
    purpose: str = "",
    *,
    router: LLMRouter | None = None,
) -> dict[str, Any]:
    """Request JSON-only output and parse with json.loads (strips markdown fences)."""
    hint = schema_hint.strip() or "a JSON object"
    json_messages = list(messages)
    json_messages.append(
        {
            "role": "user",
            "content": (
                "Respond with valid JSON only (no markdown, no commentary). "
                f"The response must be {hint}."
            ),
        }
    )
    r = router or get_router()
    result = r.chat(json_messages, purpose=purpose or "json")
    raw = strip_markdown_json(result.text)
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        try:
            parsed = json.loads(_extract_json_object(raw))
        except json.JSONDecodeError as exc:
            raise ValueError(f"LLM returned invalid JSON: {exc}\nRaw: {raw[:500]}") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object, got {type(parsed).__name__}")
    return parsed