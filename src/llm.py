from __future__ import annotations

from langchain_google_genai import ChatGoogleGenerativeAI

from src.config import Settings

_TRANSIENT_ERROR_MARKERS = (
    "503",
    "504",
    "429",
    "unavailable",
    "deadline_exceeded",
    "deadline expired",
    "resource_exhausted",
    "high demand",
    "rate limit",
    "quota",
    "timeout",
    "timed out",
)


def message_text(content) -> str:
    """Extract clean plain text from string or structured Gemini message content."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        text_parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                text_parts.append(str(block.get("text", "")))
            elif isinstance(block, str):
                text_parts.append(block)
        return "\n".join(part for part in text_parts if part).strip()
    return str(content).strip()


def is_transient_capacity_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(marker in msg for marker in _TRANSIENT_ERROR_MARKERS)


def build_chat_model(
    settings: Settings,
    model_name: str | None = None,
    temperature: float | None = None,
) -> ChatGoogleGenerativeAI:
    """Create a Gemini chat model client for the primary or fallback model."""
    kwargs = {
        "model": model_name or settings.chat_model,
        "api_key": settings.gemini_api_key,
        "max_retries": 1,
        "timeout": 30,
    }
    if temperature is not None:
        kwargs["temperature"] = temperature
    return ChatGoogleGenerativeAI(**kwargs)


def invoke_with_fallback(
    messages: list[tuple[str, str]],
    settings: Settings,
    llm=None,
    model_factory=build_chat_model,
) -> tuple[str | None, str | None, str | None]:
    """Invoke Gemini chat with automatic fallback across configured models on 429/503."""
    if llm is not None:
        response = llm.invoke(messages)
        return message_text(response.content), settings.chat_model, None

    candidate_models = (settings.chat_model, *settings.chat_fallback_models)
    last_transient_error: Exception | None = None
    for model_name in candidate_models:
        try:
            chat_model = model_factory(settings, model_name=model_name)
            response = chat_model.invoke(messages)
            return message_text(response.content), model_name, None
        except Exception as exc:
            if is_transient_capacity_error(exc):
                last_transient_error = exc
                continue
            raise

    return None, None, (str(last_transient_error) if last_transient_error else "Model unavailable.")
