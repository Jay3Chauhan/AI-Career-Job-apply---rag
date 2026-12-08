from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from typing import Any

from openai import OpenAI

from jobpilot.settings import get_settings

logger = logging.getLogger(__name__)

# Each Groq model has its own free daily token quota, so rotating models stretches the free tier.
GROQ_MODELS = ("openai/gpt-oss-20b", "openai/gpt-oss-120b", "qwen/qwen3.8-27b")
_GROQ_COOLDOWN: dict[str, float] = {}  # model -> unix time it may be retried
GEMINI_MODELS = ("gemini-3.5-flash-lite", "gemini-2.5-flash-lite", "gemini-2.0-flash-lite")
OPENROUTER_FREE_MODEL = "google/gemma-2-9b-it:free"


@dataclass
class ChatCompletionResult:
    text: str
    provider: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


def _usage_from_openai(usage: Any) -> tuple[int, int]:
    if usage is None:
        return 0, 0
    return int(getattr(usage, "prompt_tokens", 0) or 0), int(
        getattr(usage, "completion_tokens", 0) or 0
    )


def _messages_to_openai(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    return [{"role": m["role"], "content": m["content"]} for m in messages]


def chat_groq(messages: list[dict[str, str]]) -> ChatCompletionResult:
    settings = get_settings()
    if not settings.groq_api_key:
        raise RuntimeError("GROQ_API_KEY is not configured")
    client = OpenAI(
        api_key=settings.groq_api_key,
        base_url="https://api.groq.com/openai/v1",
        timeout=60,
        max_retries=1,
    )
    errors: list[str] = []
    models = [m.strip() for m in (settings.groq_models or "").split(",") if m.strip()] or list(GROQ_MODELS)
    now = time.time()
    for model in models:
        if _GROQ_COOLDOWN.get(model, 0) > now:
            errors.append(f"{model}: cooling down")
            continue
        kwargs: dict[str, Any] = {}
        if "gpt-oss" in model:
            kwargs["reasoning_effort"] = "low"
        try:
            resp = client.chat.completions.create(
                model=model,
                messages=_messages_to_openai(messages),
                **kwargs,
            )
            choice = resp.choices[0].message
            text = choice.content or ""
            pt, ct = _usage_from_openai(resp.usage)
            return ChatCompletionResult(
                text=text,
                provider="groq",
                model=model,
                prompt_tokens=pt,
                completion_tokens=ct,
            )
        except Exception as exc:
            msg = str(exc)
            cooldown = _groq_cooldown_seconds(msg)
            if cooldown:
                _GROQ_COOLDOWN[model] = time.time() + cooldown
            errors.append(f"{model}: {msg[:160]}")
            logger.debug("Groq model %s failed: %s", model, exc)
    raise RuntimeError("Groq chat failed: " + " | ".join(errors))


def _groq_cooldown_seconds(message: str) -> float:
    """How long to skip a model after an error (rate limit / missing model)."""
    if "does not exist" in message or "model_not_found" in message or "decommissioned" in message:
        return 24 * 3600
    if "429" not in message and "rate limit" not in message.lower():
        return 0
    m = re.search(r"try again in (?:(\d+)h)?(?:(\d+)m)?(?:([\d.]+)s)?", message)
    if m and any(m.groups()):
        h, mi, s = (float(g) if g else 0.0 for g in m.groups())
        return h * 3600 + mi * 60 + s + 5
    return 120 if "per day" not in message and "TPD" not in message else 3600


def _gemini_contents(messages: list[dict[str, str]]) -> tuple[str | None, str]:
    system_parts: list[str] = []
    turns: list[str] = []
    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content", "")
        if role == "system":
            system_parts.append(content)
        elif role == "assistant":
            turns.append(f"Assistant: {content}")
        else:
            turns.append(f"User: {content}")
    system = "\n\n".join(system_parts) if system_parts else None
    user_text = "\n\n".join(turns) if turns else ""
    return system, user_text


def chat_gemini(messages: list[dict[str, str]]) -> ChatCompletionResult:
    settings = get_settings()
    if not settings.google_api_key:
        raise RuntimeError("GOOGLE_API_KEY is not configured")

    system, user_text = _gemini_contents(messages)
    last_err: Exception | None = None

    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=settings.google_api_key)
        for model in GEMINI_MODELS:
            try:
                config = None
                if system:
                    config = types.GenerateContentConfig(system_instruction=system)
                resp = client.models.generate_content(
                    model=model,
                    contents=user_text,
                    config=config,
                )
                text = getattr(resp, "text", None) or ""
                if not text and getattr(resp, "candidates", None):
                    parts = resp.candidates[0].content.parts
                    text = "".join(getattr(p, "text", "") or "" for p in parts)
                um = getattr(resp, "usage_metadata", None)
                pt = int(getattr(um, "prompt_token_count", 0) or 0) if um else 0
                ct = int(getattr(um, "candidates_token_count", 0) or 0) if um else 0
                return ChatCompletionResult(
                    text=text,
                    provider="gemini",
                    model=model,
                    prompt_tokens=pt,
                    completion_tokens=ct,
                )
            except Exception as exc:
                last_err = exc
                logger.debug("Gemini model %s failed: %s", model, exc)
        raise RuntimeError(f"Gemini chat failed: {last_err}")
    except ImportError as imp_err:
        last_err = imp_err
    except Exception as exc:
        if "generate_content" not in str(exc).lower():
            logger.warning("google.genai failed, trying OpenAI-compatible Gemini: %s", exc)
        last_err = exc

    # Fallback: Google OpenAI-compatible endpoint.
    client = OpenAI(
        api_key=settings.google_api_key,
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        timeout=60,
        max_retries=1,
    )
    for model in GEMINI_MODELS:
        try:
            oai_messages = _messages_to_openai(messages)
            resp = client.chat.completions.create(model=model, messages=oai_messages)
            text = resp.choices[0].message.content or ""
            pt, ct = _usage_from_openai(resp.usage)
            return ChatCompletionResult(
                text=text,
                provider="gemini",
                model=model,
                prompt_tokens=pt,
                completion_tokens=ct,
            )
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f"Gemini chat failed: {last_err}")


def chat_openrouter(messages: list[dict[str, str]]) -> ChatCompletionResult:
    settings = get_settings()
    if not settings.openrouter_api_key:
        raise RuntimeError("OPENROUTER_API_KEY is not configured")
    client = OpenAI(
        api_key=settings.openrouter_api_key,
        base_url="https://openrouter.ai/api/v1",
        timeout=60,
        max_retries=1,
    )
    resp = client.chat.completions.create(
        model=OPENROUTER_FREE_MODEL,
        messages=_messages_to_openai(messages),
    )
    text = resp.choices[0].message.content or ""
    pt, ct = _usage_from_openai(resp.usage)
    return ChatCompletionResult(
        text=text,
        provider="openrouter",
        model=OPENROUTER_FREE_MODEL,
        prompt_tokens=pt,
        completion_tokens=ct,
    )


def chat_ollama(messages: list[dict[str, str]]) -> ChatCompletionResult:
    settings = get_settings()
    client = OpenAI(
        api_key="ollama",
        base_url=settings.ollama_base_url,
        timeout=240,
        max_retries=0,
    )
    model = settings.ollama_model
    resp = client.chat.completions.create(
        model=model,
        messages=_messages_to_openai(messages),
    )
    text = resp.choices[0].message.content or ""
    pt, ct = _usage_from_openai(resp.usage)
    return ChatCompletionResult(
        text=text,
        provider="ollama",
        model=model,
        prompt_tokens=pt,
        completion_tokens=ct,
    )


PROVIDER_CHAT_FN = {
    "groq": chat_groq,
    "gemini": chat_gemini,
    "openrouter": chat_openrouter,
    "ollama": chat_ollama,
}