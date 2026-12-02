from __future__ import annotations

from src.config import Settings
from src.llm import build_chat_model, invoke_with_fallback, message_text
from src.models import RagResponse
from src.prompts import SYSTEM_PROMPT, build_rag_human_prompt
from src.retrieval import format_evidence_context, retrieve_evidence

_message_text = message_text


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

    answer_text, model_used, error_detail = invoke_with_fallback(
        messages,
        settings,
        llm=llm,
        model_factory=model_factory,
    )
    if answer_text is not None:
        return RagResponse(
            answer=answer_text,
            evidence=evidence,
            index_empty=False,
            model_used=model_used,
        )

    candidate_models = (settings.chat_model, *settings.chat_fallback_models)
    return RagResponse(
        answer=(
            "Gemini could not generate an answer right now because the configured chat model(s) "
            f"({', '.join(candidate_models)}) returned a temporary capacity or rate-limit error. "
            "Your retrieved document evidence is still shown below."
        ),
        evidence=evidence,
        index_empty=False,
        model_used=None,
        error=error_detail,
    )
