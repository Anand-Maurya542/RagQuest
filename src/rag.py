from __future__ import annotations

from langchain_google_genai import ChatGoogleGenerativeAI

from src.config import Settings
from src.models import RagResponse
from src.prompts import SYSTEM_PROMPT, build_rag_human_prompt
from src.retrieval import format_evidence_context, retrieve_evidence

_TRANSIENT_ERROR_MARKERS = (
    "503",
    "429",
    "unavailable",
    "resource_exhausted",
    "high demand",
    "rate limit",
    "quota",
)


def _message_text(content) -> str:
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


def _is_transient_capacity_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(marker in msg for marker in _TRANSIENT_ERROR_MARKERS)


def build_chat_model(settings: Settings, model_name: str | None = None) -> ChatGoogleGenerativeAI:
    """Create a Gemini chat model client for the primary or fallback model."""
    return ChatGoogleGenerativeAI(
        model=model_name or settings.chat_model,
        api_key=settings.gemini_api_key,
        max_retries=1,
        timeout=30,
    )


def answer_question(
    question: str,
    vector_store,
    settings: Settings,
    top_k: int | None = None,
    index_chunk_count: int | None = None,
    llm=None,
    model_factory=build_chat_model,
) -> RagResponse:
    """Retrieve evidence and generate a grounded answer, falling back on 429/503 errors."""
    clean_question = question.strip()
    if not clean_question:
        raise ValueError("Please enter a question.")

    if index_chunk_count == 0:
        return RagResponse(
            answer=(
                "No documents are currently indexed in PostgreSQL/pgvector. "
                "Upload or index at least one PDF, DOCX, TXT, or Markdown document first."
            ),
            evidence=[],
            index_empty=True,
        )

    evidence = retrieve_evidence(clean_question, vector_store, settings, top_k=top_k)
    if not evidence:
        return RagResponse(
            answer="I could not find any relevant indexed passages to answer this question.",
            evidence=[],
            index_empty=False,
        )

    context = format_evidence_context(evidence)
    human_prompt = build_rag_human_prompt(clean_question, context)
    messages = [
        ("system", SYSTEM_PROMPT),
        ("human", human_prompt),
    ]

    if llm is not None:
        response = llm.invoke(messages)
        return RagResponse(
            answer=_message_text(response.content),
            evidence=evidence,
            index_empty=False,
            model_used=settings.chat_model,
        )

    candidate_models = (settings.chat_model, *settings.chat_fallback_models)
    last_transient_error: Exception | None = None
    for model_name in candidate_models:
        try:
            chat_model = model_factory(settings, model_name=model_name)
            response = chat_model.invoke(messages)
            return RagResponse(
                answer=_message_text(response.content),
                evidence=evidence,
                index_empty=False,
                model_used=model_name,
            )
        except Exception as exc:
            if _is_transient_capacity_error(exc):
                last_transient_error = exc
                continue
            raise

    return RagResponse(
        answer=(
            "Gemini could not generate an answer right now because the configured chat model(s) "
            f"({', '.join(candidate_models)}) returned a temporary capacity or rate-limit error. "
            "Your retrieved document evidence is still shown below."
        ),
        evidence=evidence,
        index_empty=False,
        model_used=None,
        error=str(last_transient_error) if last_transient_error else "Model unavailable.",
    )
