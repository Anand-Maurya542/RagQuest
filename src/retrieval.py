from __future__ import annotations

from src.config import Settings
from src.models import EvidenceItem


def retrieve_evidence(
    question: str,
    vector_store,
    settings: Settings,
    top_k: int | None = None,
    filter: dict | None = None,
) -> list[EvidenceItem]:
    """Search the vector store for Top-K chunks and attach source labels and metadata."""
    k = top_k or settings.retrieval_top_k
    if hasattr(vector_store, "similarity_search_with_score"):
        pairs = vector_store.similarity_search_with_score(question, k=k, filter=filter)
    else:
        docs = vector_store.similarity_search(question, k=k)
        pairs = [(doc, None) for doc in docs]

    evidence: list[EvidenceItem] = []
    for index, (doc, score) in enumerate(pairs, start=1):
        metadata = doc.metadata or {}
        evidence.append(
            EvidenceItem(
                label=f"S{index}",
                source=str(metadata.get("source", "Unknown source")),
                file_type=str(metadata.get("file_type", "unknown")),
                page=metadata.get("page"),
                chunk_index=metadata.get("chunk_index"),
                start_index=metadata.get("start_index"),
                document_id=metadata.get("document_id"),
                score=float(score) if score is not None else None,
                content=doc.page_content,
            )
        )
    return evidence


def format_evidence_context(evidence: list[EvidenceItem]) -> str:
    """Format retrieved EvidenceItems into clearly delimited [S1]..[Sk] blocks."""
    blocks: list[str] = []
    for item in evidence:
        location_parts = [f"Source: {item.source}"]
        if item.page is not None:
            location_parts.append(f"page {item.page}")
        else:
            location_parts.append(f"{item.file_type.upper()} (no PDF page)")
        if item.chunk_index is not None:
            location_parts.append(f"chunk {item.chunk_index}")
        header = f"[{item.label}] " + ", ".join(location_parts)
        blocks.append(f"{header}\n<evidence_text>\n{item.content}\n</evidence_text>")
    return "\n\n---\n\n".join(blocks)
