# MWI Intelligence — Engineering Learning & Revision Guide

A practical, codebase-grounded guide to every AI, retrieval, database, prompt, UI, reliability, and security concept used in **MWI Intelligence**. Every topic maps directly to files, functions, and real data records (`CR-208`, `PAY-8801`, `EM-0013`, `s3://mwi-staging-webrtc-sdk-01`) in this repository.

---

## Table of Contents

- [End-to-End Request Lifecycle](#end-to-end-request-lifecycle)
- [Part 1: RAG Fundamentals](#part-1-rag-fundamentals)
- [Part 2: Multi-Source Retrieval](#part-2-multi-source-retrieval)
- [Part 3: Prompt Engineering](#part-3-prompt-engineering)
- [Part 4: Citations and Trust](#part-4-citations-and-trust)
- [Part 5: Streamlit and UI Engineering](#part-5-streamlit-and-ui-engineering)
- [Part 6: Reliability and Operations](#part-6-reliability-and-operations)
- [Part 7: Domain Knowledge from the Dataset](#part-7-domain-knowledge-from-the-dataset)
- [Part 8: Debugging Playbook](#part-8-debugging-playbook)
- [Part 9: Revision Aids](#part-9-revision-aids)
- [Planned / Not Yet Implemented](#planned--not-yet-implemented)

---

## End-to-End Request Lifecycle

```mermaid
sequenceDiagram
    actor User
    participant UI as Streamlit UI (app.py)
    participant Chat as src/chat_assistant.py
    participant Graph as src/orchestrator.py (LangGraph)
    participant Stores as 5 Data Sources (PGVector, SQLite, Logs, Emails, Slack)
    participant Gemini as Google Gemini

    User->>UI: Submits question (or clicks chip)
    UI->>Chat: retrieve_evidence_for_question(q, settings, history)
    Chat->>Chat: build_retrieval_question(q, last 8 msgs)
    Chat->>Graph: run_orchestrator(retrieval_q, synthesis_llm=stub)
    Graph->>Gemini: classify_query -> QueryClassification
    Graph->>Stores: Query documents, SQLite, logs, emails, slack
    Stores-->>Graph: Raw chunks, rows, log lines, comms
    Chat->>Stores: _enrich_per_source_coverage() (docs k=12, email/slack threads)
    Chat-->>UI: Merged EvidenceRecord[] + SqlQueryOutput
    UI->>Chat: stream_formatted_answer(q, state, settings, temp=0.1)
    Chat->>Gemini: Stream grounded Answer + Supporting Evidence
    Gemini-->>UI: Streamed response
    UI->>Chat: generate_followup_suggestions(temp=0.3)
    UI->>UI: st.rerun() -> render collapsed Evidence, chips, actions, follow-ups
```

---

## Part 1: RAG Fundamentals

### 1. What RAG Is and Why It Beats a Plain LLM for Enterprise Data

- **What it is**: Retrieval-Augmented Generation (RAG) fetches relevant passages from private data sources at query time and injects them into the model's prompt instead of relying on weights memorized during pretraining. Think of an open-book exam where the model must answer from the reference binder on the desk rather than guessing from memory.
- **Why it matters here**: Public LLMs have zero knowledge of Media Wave Interactive's internal monetization thresholds (`POL-MON-004`), `Q3_2026_Financial_Summary.pdf`, or creator `CR-208`'s KYC exception. Even if you could fine-tune, policies and payouts change daily.
- **How this project uses it**: Standalone Milestone 1 RAG lives in `src/rag.py` (`answer_question`), while the multi-source chat flow runs through `retrieve_evidence_for_question()` and `stream_formatted_answer()` in `src/chat_assistant.py`:
  ```python
  evidence = retrieve_evidence(clean_question, vector_store, settings, top_k=top_k)
  if not evidence:
      return RagResponse(answer="I could not find any relevant indexed passages...", evidence=[], index_empty=False)
  context = format_evidence_context(evidence)
  human_prompt = build_rag_human_prompt(clean_question, context)
  ```
- **Common mistakes / pitfalls**: Treating RAG as just vector search—without prompt grounding rules, LLMs happily blend retrieved snippets with fabricated details; conversely, failing to retrieve a key page leaves the LLM unable to answer even though the answer sits on disk.
- **Key takeaway**: RAG turns private enterprise data into inspectable runtime context so answers stay current, auditable, and grounded.

### 2. Chunking (Size, Overlap, Tradeoffs)

- **What it is**: Chunking breaks long PDFs, DOCX files, and Markdown guides into smaller text windows before embedding them. Overlap duplicates a slice of the boundary text across neighboring chunks so sentences split at a boundary remain intact. Like cutting a legal contract into overlapping index cards so no clause gets severed in half.
- **Why it matters here**: Documents in `data/documents/` span multi-page policies (`MWI_Creator_Monetization_Policy_v4.pdf`) and financial reports (`Q3_2026_Financial_Summary.pdf`). Too large a chunk blurs distinct topics into one average embedding; too small a chunk strips surrounding conditions like `"watch_hours_q3 >= 10000 and kyc_status = 'VERIFIED'"`.
- **How this project uses it**: `split_documents()` in `src/chunking.py` splits extracted `Document` pages with `RecursiveCharacterTextSplitter` (`CHUNK_SIZE=1000`, `CHUNK_OVERLAP=150`):
  ```python
  splitter = RecursiveCharacterTextSplitter(
      chunk_size=settings.chunk_size,
      chunk_overlap=settings.chunk_overlap,
      add_start_index=True,
  )
  chunks = splitter.split_documents(documents)
  for index, chunk in enumerate(chunks):
      chunk.metadata["chunk_index"] = index
  ```
- **Common mistakes / pitfalls**: Setting `chunk_overlap >= chunk_size` (blocked by `get_settings()` in `src/config.py`), or dropping `page` metadata during splitting so citations lose `#pN`.
- **Key takeaway**: Chunking balances retrieval precision against local context while preserving origin metadata on every slice.

### 3. Embeddings and Vector Similarity

- **What it is**: An embedding model converts text into a fixed-length numeric vector where semantically related texts point in similar directions. Cosine distance compares vector angles so `"KYC blocked disbursement"` matches `"mandatory onboarding payout"` even without identical keywords. Think of placing books in a library by meaning coordinates rather than alphabetical title.
- **Why it matters here**: Policy questions often paraphrase database fields or internal jargon; embeddings allow dense semantic matching across 278 chunks from 30 documents (`data/documents/`).
- **How this project uses it**: `GeminiRetrievalEmbeddings` in `src/embeddings.py` uses `gemini-embedding-001` at `768` dimensions with asymmetric task types (`RETRIEVAL_DOCUMENT` at index time vs `RETRIEVAL_QUERY` at query time) and L2 normalization:
  ```python
  @staticmethod
  def _normalize(vector: list[float]) -> list[float]:
      """L2-normalize embeddings so truncated Matryoshka vectors preserve cosine geometry."""
      norm = math.sqrt(sum(value * value for value in vector))
      if norm == 0:
          return vector
      return [value / norm for value in vector]
  ```
- **Common mistakes / pitfalls**: Indexing chunks at one dimension (e.g., `768`) and querying with another, or forgetting L2 normalization on Matryoshka-truncated vectors—both corrupt similarity rankings (`verify_embedding_dimension()` guards this in `src/vector_store.py`).
- **Key takeaway**: Asymmetric task-typed, L2-normalized embeddings let semantic search bridge wording gaps between questions and documents.

### 4. Vector Store, Top-K Retrieval, and Similarity Scores

- **What it is**: A vector store indexes embedding vectors alongside structured metadata columns and executes fast nearest-neighbor search returning the `k` closest matches (`top-k`). In `pgvector` cosine distance, **smaller** scores (`0.26`) are closer matches than larger scores (`0.33`). Like finding the 5 nearest coffee shops by straight-line distance—lowest distance wins.
- **Why it matters here**: PostgreSQL + `pgvector` (`public.document_chunks`) persists document vectors across restarts in Docker (`docker-compose.yml`), returning scores alongside page/source columns so every chunk stays traceable.
- **How this project uses it**: `build_vector_store()` in `src/vector_store.py` configures `PGVectorStore`, and `retrieve_evidence()` in `src/retrieval.py` runs `similarity_search_with_score`:
  ```python
  k = top_k or settings.retrieval_top_k
  pairs = vector_store.similarity_search_with_score(question, k=k, filter=filter)
  for index, (doc, score) in enumerate(pairs, start=1):
      metadata = doc.metadata or {}
      evidence.append(EvidenceItem(label=f"S{index}", source=str(metadata.get("source")), ...))
  ```
- **Common mistakes / pitfalls**: Sorting `pgvector` distance scores in descending order instead of ascending—when fixing `_collect_focused_leads()` in `src/chat_assistant.py`, sorting documents descending accidentally promoted weaker chunks (`0.33`) ahead of stronger ones (`0.28`)! Also keeping `top_k=5` too small cut off `Q3_2026_Financial_Summary.pdf#p2` (`score=0.2829` vs earlier matches).
- **Key takeaway**: Always verify whether a retriever returns **distance** (lower is better) or **similarity** (higher is better), and pick `k` wide enough for multi-document questions.

### 5. Re-ranking and Merging Results

- **What it is**: Multi-stage retrieval first fetches a broader pool of candidate chunks from multiple queries or sources, then deduplicates, re-scores, and trims to a balanced final set. Think of gathering candidate files from five departments onto one table, removing duplicates, and keeping the sharpest items from each folder.
- **Why it matters here**: Without per-source merging and capping, 100 SQL rows or one noisy 7-message email thread (`THR-0037`) can crowd out critical single hits like `EM-0013` or `Q3_2026_Financial_Summary.pdf#p2`.
- **How this project uses it**: `_enrich_per_source_coverage()` in `src/chat_assistant.py` merges orchestrator hits with expanded docs (`k=12`), direct + lead-focused email/Slack/log hits, and sibling thread replies, deduplicates by best score per `(source_type, identifier)`, sorts docs ascending (cosine distance) and comms descending (keyword score), and applies per-source caps:
  ```python
  per_source_cap = {"document": 10, "sql": 5, "email": 10, "slack": 14, "log": 8}
  for stype in ("document", "sql", "email", "slack", "log"):
      typed = [r for r in deduped if r.source_type == stype]
      if stype == "document":
          typed.sort(key=lambda r: float(r.relevance) if r.relevance is not None else 9.9)
      elif stype in ("email", "slack", "log"):
          typed.sort(key=lambda r: -(float(r.relevance) if r.relevance is not None else 0.0))
      merged.extend(typed[: per_source_cap[stype]])
  ```
  *(Note: Dedicated neural cross-encoder reranking is **Planned / Not yet implemented**.)*
- **Common mistakes / pitfalls**: Assigning hardcoded high synthetic scores (`0.65`) to expanded thread siblings—doing so vaulted weak email threads above direct search hits until we changed sibling scores to `parent_score - 0.01`.
- **Key takeaway**: Deduplicating by canonical key and enforcing balanced per-source caps stops high-volume sources from starving quieter ones.

### 6. Hybrid Retrieval (Semantic + Keyword)

- **What it is**: Semantic vector search excels on paraphrased concepts (`"mandatory onboarding requirements"`), while exact keyword/identifier matching excels on literal tokens like `CR-208`, `PAY-8801`, `s3://mwi-staging-webrtc-sdk-01`, or `PG_ERR_4092`. Combining both covers natural language and exact identifiers.
- **Why it matters here**: Enterprise investigations mix conceptual policy prose with exact IDs, IPs, error codes, and filenames.
- **How this project uses it**: Documents use dense `pgvector` embeddings (`src/retrieval.py`), while logs, emails, and Slack use token-weighted keyword scoring (`_score_text()` in `src/comms_logs.py`) giving `3.0` weight to identifier/hyphen/dot tokens (`CR-208`, `s3://...`) vs `1.0` for plain words, plus `_enrich_per_source_coverage()` running follow-up searches seeded with entity leads discovered from SQL and docs:
  ```python
  if any(ch in term for ch in ("-", "_", ".", ":")) or len(term) >= 10:
      score += 3.0
  else:
      score += 1.0
  ```
  *(Note: Sparse BM25 over `pgvector` documents or dense vector search over Slack/emails/logs is **Planned / Not yet implemented**.)*
- **Common mistakes / pitfalls**: Gluing too many noisy tokens (`EMP-021`, `EMP-032` from Town Hall minutes) into one giant keyword string, which dilutes normalized match ratios in `search_emails_data()` and `search_slack_data()`.
- **Key takeaway**: Pair semantic search for prose policies with weighted exact-ID search (and clean lead queries) for operational records.

### 7. Context Window and Prompt Budget

- **What it is**: Every LLM call has a token ceiling, and stuffing tens of thousands of noisy tokens slows latency, increases cost, and degrades attention ("lost in the middle"). Prompt budgeting trims per-chunk length, row counts, and history length to keep the prompt sharp.
- **Why it matters here**: A 100-row SQL dump or 50 long emails easily balloons the prompt past 50K–100K characters and triggers rate limits (`429` TPM quotas).
- **How this project uses it**: `src/chat_assistant.py` bounds every section: `format_conversation_history()` keeps only the last `8` messages capped at `500` chars each; `build_evidence_items_and_text()` caps SQL rows formatted into the prompt at `max_sql_rows=15` (sorting corroborated entity rows first), docs/emails at `1200` chars, Slack at `1000` chars, and logs at `900` chars (`debug_q1_retrieval.py` measured `31,238` chars / `43` records for Q1).
- **Common mistakes / pitfalls**: Truncating SQL results *before* sorting by entity match—before Step 2, unprioritized `LIMIT 100` SQL rows hid `creators:CR-208` behind unrelated rows.
- **Key takeaway**: Budget tokens deliberately by prioritizing high-corroboration records before slicing to prompt limits.

### 8. Hallucination and How Grounding Reduces It

- **What it is**: Hallucination happens when an LLM generates plausible-sounding names, numbers, citations, or causal claims not backed by source facts. Grounding restricts the model to retrieved evidence, separates untrusted data from instructions, and forces explicit abstention (`UNAVAILABLE`) when data is missing.
- **Why it matters here**: Inventing a payout amount (`₹5,00,000` vs `₹4,20,000`) or blaming DMCA strikes for an infrastructure OOM crash invalidates an audit report.
- **How this project uses it**: `ANSWER_PROMPT_TEMPLATE` (`src/chat_assistant.py`) and `SYSTEM_PROMPT` (`src/prompts.py`) mandate: `"Use ONLY the retrieved evidence"`, `"Never invent IDs, amounts, names, or line numbers"`, `"write UNAVAILABLE"`, and cite exact sources; downstream `resolve_citations_in_text()` checks every cited ID against retrieved sources.
- **Common mistakes / pitfalls**: Asking a model `"summarize what happened"` without an explicit abstention rule or concrete format—models will smoothly bridge missing steps with guesses.
- **Key takeaway**: Grounding combines tight evidence retrieval, explicit abstention rules (`UNAVAILABLE`), and programmatic citation verification.

---

## Part 2: Multi-Source Retrieval

### 1. Why Different Sources Need Different Retrieval Methods

- **What it is**: Enterprise knowledge lives in incompatible shapes—narrative PDFs, normalized relational tables, streaming line-delimited logs, email threads, and chat conversations—so a single vector index cannot answer aggregations cleanly or preserve SQL joins and log line numbers.
- **Why it matters here**: Answering Q1 requires policy thresholds (PDF), exact payout math and approval FK (`creators` joined with `payouts` in SQLite), exception justification (`EM-0013`/`EM-0014` thread), and rush-batch context (`SL-0158`–`SL-0198` Slack replies).
- **How this project uses it**: `src/tools.py` exposes five specialized tools: `search_documents` (`pgvector`), `query_business_database` (NL-to-SQL over `SQLite`/`PostgreSQL`), `search_logs_tool` (line-numbered file stream), `search_emails_tool` (`emails.json` + attachments), and `search_slack_tool` (`messages.json` joined with `channels.json` & `users.json`).
- **Common mistakes / pitfalls**: Flattening SQLite tables into vector text chunks, which breaks `SUM()`, `COUNT()`, `JOIN`, and `GROUP BY` accuracy.
- **Key takeaway**: Match the retrieval mechanism to each source's native structure—vectors for prose, SQL for tables, line scanners for logs, and thread-aware search for messaging.

### 2. Text-to-SQL Against SQLite and Its Safety Risks

- **What it is**: Text-to-SQL translates a user's English question into a `SELECT` query using the database schema. Because an LLM takes untrusted user input (and could hallucinate destructive or privileged SQL), execution requires AST validation, table allowlisting, read-only connections, and row/timeout limits. Think of giving an intern a read-only library catalog terminal inside a locked room instead of admin shell access.
- **Why it matters here**: `data/database/mwi_enterprise.db` has `11` tables (`3,299` rows). Letting a generated query run `DELETE`, `DROP`, read files (`pg_read_file`), or scan `sqlite_master`/`pg_catalog` would be a severe security vulnerability.
- **How this project uses it**: `generate_sql_plan()` (`src/sql_qa.py`) asks Gemini for a `SqlGenerationPlan`, `validate_read_only_sql()` (`src/sql_executor.py`) parses with `sqlparse` allowing only single `SELECT`/`WITH` statements over allowlisted tables, and `execute_sqlite_readonly()` (`src/sqlite_executor.py`) opens URI `?mode=ro` with `PRAGMA query_only = ON` and a `MAX_SQL_ROWS` wrapper:
  ```python
  uri = f"file:{db_path.resolve()}?mode=ro"
  with sqlite3.connect(uri, uri=True, timeout=max(1.0, settings.sql_timeout_ms / 1000.0)) as conn:
      conn.row_factory = sqlite3.Row
      conn.execute("PRAGMA query_only = ON")
      cursor = conn.execute(wrapped_sql, (settings.max_sql_rows + 1,))
  ```
- **Common mistakes / pitfalls**: Trusting naive `"if 'DROP' not in sql"` substring checks (easily bypassed by comments, semicolons, or `WITH d AS (DELETE ...)` CTEs), or forgetting dialect quirks like PostgreSQL `ILIKE` vs SQLite `LIKE` (`_query_sqlite_nl` rewrites `ILIKE` -> `LIKE` and retries missing-column errors).
- **Key takeaway**: Never execute LLM-generated SQL without AST validation, table allowlisting, read-only DB transactions, and row/time bounds.

### 3. Per-Source Retrieval Coverage

- **What it is**: Multi-source routers sometimes skip useful sources or stop after 1–2 easy hits, leaving answers incomplete. Per-source retrieval ensures every relevant data store runs and contributes a minimum quota of chunks before final ranking.
- **Why it matters here**: In early Q1 runs, `orchestrator` stopped short or let Slack/email hits get flooded out, producing answers lacking `Q3_2026_Financial_Summary.pdf` (`#p2`), `EM-0013`, or `SL-0159` / `SL-0198`.
- **How this project uses it**: `retrieve_evidence_for_question()` runs `run_orchestrator()` and passes its state into `_enrich_per_source_coverage()` (`src/chat_assistant.py`), which expands doc `top_k=max(12, retrieval_top_k+7)`, searches emails/Slack/logs independently with focused leads, and expands matching threads (`_expand_email_threads`, `_expand_slack_threads`) before capping per source type.
- **Common mistakes / pitfalls**: Mixing all 5 sources into one flat global Top-10 list—20 noisy log lines or 10 docs can completely zero out Slack or emails.
- **Key takeaway**: Query and budget each source type explicitly so corroborating threads across silos always reach the final synthesis prompt.

### 4. Metadata Travel Along Every Chunk

- **What it is**: Metadata is structured provenance attached to every retrieved text snippet—PDF filename & 1-based page number, SQL table & primary key, email ID & UTC timestamp, Slack channel & thread timestamp, or log filename & 1-based line number.
- **Why it matters here**: Without exact provenance attached at ingestion/search time, the LLM cannot cite `#p2` or `line 7108`, and the UI cannot link clickable chips back to verbatim evidence.
- **How this project uses it**: `extract_documents()` (`src/ingestion.py`) stamps `page`, `source`, `document_id`, `file_type`; `_extract_log_metadata()` (`src/comms_logs.py`) stamps `line_number`, `timestamp_utc`, `event_type`, `actor_ip`, `resource`; all five normalize into `EvidenceRecord` (`src/orchestrator_schemas.py`).
- **Common mistakes / pitfalls**: Merging pages before chunking (losing `#pN`) or concatenating raw log snippets without keeping `line_number` inside `metadata`.
- **Key takeaway**: Text without provenance is hearsay—every pipeline stage must preserve source IDs, pages, lines, and UTC timestamps.

### 5. Cross-Source Evidence Linking

- **What it is**: Real business events leave footprints across multiple independent systems (`CR-208` in SQLite, `EM-0013` in email, `SL-0196` in Slack, `#p2` in financial docs). Linking uses identifiers discovered in one source to pull missing context from the others.
- **Why it matters here**: No single document tells the whole story of `PAY-8801` or `INC-2026-019`: SQL has numbers (`₹4,20,000`, `PENDING`), docs state rules (`≥ 10,000` hours, `VERIFIED`), emails explain intent (`Diwali` exception), and Slack reveals informal audit pushback (`SL-0196`–`SL-0198`).
- **How this project uses it**: `_extract_orchestrator_leads()` (`src/orchestrator.py`) and `_collect_focused_leads()` (`src/chat_assistant.py`) extract entity IDs (`CR-*`, `PAY-*`, `s3://*`, `INC-*`) with regex `_ENTITY_TOKEN_RE` after docs/SQL run, then feed those leads into downstream email/Slack/log searches and SQL row prioritization inside `build_evidence_items_and_text()`.
- **Common mistakes / pitfalls**: Allowing unrelated secondary IDs (`CR-114` or town-hall `EMP-021`) to consume the lead token budget ahead of primary entity IDs (`CR-208`).
- **Key takeaway**: Two-hop lead extraction turns a cold keyword query into surgical cross-system correlation.

---

## Part 3: Prompt Engineering

### 1. System Prompt Structure, Strict Output Formats, and Rules

- **What it is**: Separating instructions, format schema, rules, examples, history, and retrieved data into clear labeled sections tells the model *what* format to output and *how* to treat each input block.
- **Why it matters here**: MWI's chat UI parses the output programmatically (`split_answer_and_evidence()` looks for `Answer:` and `Supporting Evidence:`, and `resolve_citations_in_text()` parses exact ID formats). Unstructured prose essays break parsing and force users to hunt for key figures.
- **How this project uses it**: `ANSWER_PROMPT_TEMPLATE` in `src/chat_assistant.py` defines strict `OUTPUT FORMAT`, `RULES` (`1–13`), `EXAMPLE 1`, `EXAMPLE 2`, and `NOW ANSWER`:
  ```python
  def build_answer_prompt(question: str, evidence: str, history: str) -> str:
      clean_history = (history or "").strip() or "None (first turn in conversation)."
      clean_evidence = (evidence or "").strip() or "No supporting evidence records were retrieved."
      return ANSWER_PROMPT_TEMPLATE.format(
          history=clean_history,
          evidence=clean_evidence,
          question=(question or "").strip(),
      )
  ```
- **Common mistakes / pitfalls**: Leaving formatting vague (`"be clear and cite sources"`), which produces inconsistent headings, currency formats (`INR` vs `₹`), and merged claims.
- **Key takeaway**: When downstream UI components parse model output, strict prompt templates are part of your API contract.

### 2. Few-Shot Examples and Why They Work

- **What it is**: Providing 1–3 complete input/output demonstrations (`EXAMPLE 1` & `EXAMPLE 2`) inside the prompt anchors style, citation syntax, Indian currency grouping (`₹4,20,000`), derivations, and bullet granularity far more reliably than prose rules alone.
- **Why it matters here**: Models frequently drift on formatting (`$`, western commas `420,000`, verbose paragraphs) unless shown exact exemplars.
- **How this project uses it**: `ANSWER_PROMPT_TEMPLATE` embeds complete reference answers for Q1 (`AetherStream` / `CR-208` / `PAY-8801`) and Q2 (`s3://mwi-staging-webrtc-sdk-01` / `Section 4.2`), showing exact bullet labels, derivations, and ordered `Supporting Evidence:` categories.
- **Common mistakes / pitfalls**: Writing contradictory rules vs examples (e.g., asking for a bold `<20`-word first bullet while the few-shot example starts with a 30-word unbolded bullet—we observed Gemini copy `EXAMPLE 1` verbatim over Rule 10 on Q1!).
- **Key takeaway**: Models imitate few-shot examples even more strongly than abstract rules, so keep your examples 100% aligned with your rules.

### 3. "Use ONLY the Evidence" Grounding & the UNAVAILABLE Rule

- **What it is**: Negative constraints instruct the model never to fill gaps from pretraining memory and give it an explicit fallback token (`UNAVAILABLE`) when data is missing from the prompt.
- **Why it matters here**: In audits, saying `"inbound notice timestamps are UNAVAILABLE"` is safe and actionable, whereas guessing a timestamp or approval ID creates false accountability.
- **How this project uses it**: Rule 3 of `ANSWER_PROMPT_TEMPLATE`: *"Never invent IDs, amounts, names, or line numbers. If a requested detail is not in the evidence, write 'UNAVAILABLE' for that item and say what is missing in one short clause."* `_collect_limitations()` (`src/chat_assistant.py`) detects `"UNAVAILABLE"` in answers to display a subtle amber `"Some data was unavailable"` note in the UI.
- **Common mistakes / pitfalls**: Penalizing uncertainty or forgetting an explicit escape hatch, which pressures LLMs into guessing.
- **Key takeaway**: Give the model an explicit `UNAVAILABLE` escape valve so it prefers honest gaps over fluent fiction.

### 4. Low Temperature for Factual Tasks

- **What it is**: Temperature controls sampling randomness (`0.0` is nearly deterministic/greedy; higher values like `0.7+` increase variety). Factual synthesis needs low temperature, while creative brainstorming tolerates slightly higher temperature.
- **Why it matters here**: Changing numbers, IDs, or rule adherence stochastically hurts investigation reproducibility.
- **How this project uses it**: `app.py` calls `stream_formatted_answer(..., temperature=0.1)` for grounded answers and `generate_followup_suggestions(..., temperature=0.3)` for varied follow-up question ideas (`src/chat_assistant.py`).
- **Common mistakes / pitfalls**: Assuming every hosted model respects `temperature`—for instance, live tests logged `UserWarning: Model 'gemini-3.8-flash' uses fixed sampling defaults; the sampling parameter(s) temperature will be ignored.` Even then, explicit `temperature=0.1` remains good portable hygiene across fallback models.
- **Key takeaway**: Keep answer-generation temperature low (`0.0–0.2`) and reserve higher values (`0.3+`) only for tasks like follow-up generation.

### 5. Handling Conversation History for Follow-Up Questions

- **What it is**: Passing recent turns (`role` + `content`) lets the model resolve pronouns and elliptical references (`"which of those?"`, `"who approved it?"`) without treating old chat answers as primary evidence for new claims.
- **Why it matters here**: In multi-turn investigations, users naturally ask `"Did Account Manager Arjun Sen cite specific metrics?"` after reading an answer about `CR-208`.
- **How this project uses it**: `app.py` slices the last 8 non-error messages (`prior_history`); `format_conversation_history()` (`src/chat_assistant.py`) formats each turn (`<= 500` chars), and `build_retrieval_question()` prepends it to the query sent to `run_orchestrator()` while Rule 7 constrains synthesis: *"use the conversation history only to resolve references... Facts must still come from the retrieved evidence."*
  ```python
  # TODO: Add a first-class conversation_history parameter to run_orchestrator instead of packing context into the question string.
  ```
- **Common mistakes / pitfalls**: Passing unbounded full chat transcripts (blowing up token cost and distracting retrieval with stale keywords from unrelated earlier topics) or trusting stale assistant prose instead of re-retrieving source records.
- **Key takeaway**: Bound recent history strictly (`6–10` turns) and use it only to resolve references, never as a substitute for fresh retrieval.

### 6. Confirmed Fact vs Supported Hypothesis vs Inconclusive (Finding Taxonomy)

- **What it is**: Epistemic classification labels claims by evidentiary strength rather than mixing hard database facts, circumstantial patterns, policy rules, and unresolved gaps at equal confidence.
- **Why it matters here**: A policy saying KYC *must* be verified (`POLICY_ONLY`) does not prove an incident occurred; an IP cluster in gifting logs is an anomaly (`ANOMALY_DETECTED`), not proof of fraud; and missing pre-Oct-1 transactions keep causal impact `INCONCLUSIVE`.
- **How this project uses it**: `src/investigation_schemas.py` (`EvidenceClassification`), `frontend/styles/theme.py` (`CLASSIFICATION_TONE_MAP`), and `src/prompts.py` (`INVESTIGATION_REPORT_SYSTEM_PROMPT`) enforce distinct categories (`CONFIRMED_FACT`, `SUPPORTED_HYPOTHESIS`, `ANOMALY_DETECTED`, `POLICY_ONLY`, `INCONCLUSIVE`, `NOT_SUPPORTED`, `NON_COMPARABLE_SCOPE`). In the chat prompt (`ANSWER_PROMPT_TEMPLATE` Rule 13), the model explicitly distinguishes confirmed facts from inference.
- **Common mistakes / pitfalls**: Treating correlation (`creator A got a DMCA strike and revenue fell`) or `DENIED` log lines as `CONFIRMED_FACT` proof of causation or breach.
- **Key takeaway**: Strong analytical systems separate observed facts, policy baselines, hypotheses, and unanswered gaps explicitly.

---

## Part 4: Citations and Trust

### 1. Why Citations Are the Core of a Trustworthy RAG UI

- **What it is**: Citations turn an AI answer from an opaque assertion into a verifiable workspace where any reviewer can click from a claim straight to the raw SQL row, PDF page, email, Slack post, or log line.
- **Why it matters here**: Finance, Legal, and Security investigators cannot act on `"EMP-040 approved ₹4,20,000"` unless they can inspect `PAY-8801`, `EM-0014`, and `SL-0197` in two clicks.
- **How this project uses it**: Every answer bullet uses standardized citation identifiers, which `_render_citation_chips()` (`app.py`) turns into clickable buttons opening `@st.dialog("Source Evidence")`.
- **Common mistakes / pitfalls**: Showing fake static citations or only filenames (`"MWI_Creator_Monetization_Policy_v4.pdf"`) without `#pN` or `line N`, forcing users to search 30 files manually.
- **Key takeaway**: Trust comes from one-click verifiability back to exact raw evidence, not confident tone.

### 2. Parsing Citation IDs with Regex and Expanding Ranges

- **What it is**: Models frequently compress consecutive IDs into human ranges like `SL-0158–SL-0159`, `(#p1–#p3)`, or `lines 7219–7268`. Regex extractors and range expanders turn those textual references back into discrete lookup keys (`SL-0158`, `SL-0159`).
- **Why it matters here**: Retrieved source objects are keyed individually (`EM-0013`, `EM-0014`, `cloud_acl_audit.json:7108`). Without range expansion, `EM-0013–EM-0014` or `#p1–#p3` would fail lookup.
- **How this project uses it**: `resolve_citations_in_text()` (`src/chat_assistant.py`) applies `_DOC_CITE_RE`, `_CR_CITE_RE`, `_PAY_RANGE_CITE_RE`, `_STR_CITE_RE`, `_EM_RANGE_CITE_RE`, `_SL_RANGE_CITE_RE`, `_LOG_FILE_CITE_RE`, `_STANDALONE_LINE_RE`, and `_INC_CITE_RE`, backed by bounded expanders `_expand_numeric_range()` (`<= 50`) and `_expand_int_range()` (`<= 100`):
  ```python
  def _expand_numeric_range(prefix: str, start_s: str, end_s: str | None, width: int = 4) -> list[str]:
      if not end_s:
          return [f"{prefix}{start_s}"]
      start_i, end_i = int(start_s), int(end_s)
      if end_i < start_i or (end_i - start_i) > 50:
          return [f"{prefix}{start_s}", f"{prefix}{end_s}"]
      return [f"{prefix}{n:0{width}d}" for n in range(start_i, end_i + 1)]
  ```
- **Common mistakes / pitfalls**: Expanding huge arbitrary ranges like `1-999999` (OOM risk—guarded by max `50`/`100` bounds), or misclassifying payload CSV filenames mentioned inside text (like `payout_ledger_q3_2026.csv` inside an S3 bucket alert) as local `data/logs/` files (`resolve_citations_in_text` explicitly checks `is_payload_asset`).
- **Key takeaway**: Bound your regex range expanders and distinguish cited log files from payload filenames mentioned inside evidence.

### 3. Verifying Citations and Flagging "Unverified" Ones

- **What it is**: Citation verification cross-checks every parsed citation in the model's answer against the actual retrieved source dictionary (`verified = len(matched) > 0`), visually warning users if the LLM named an ID that was never retrieved.
- **Why it matters here**: Models occasionally recall plausible IDs (`EM-9999`, `SL-0199`, or an unretrieved page `#p1` alongside `#p2–#p3`) from pattern completion or range guessing.
- **How this project uses it**: `resolve_citations_in_text()` tracks both `verified` (`bool`) and `missing_ids` (`list[str]`); `_render_chip_grid()` (`app.py`) renders unverified citations with `⚠` and a dashed amber CSS marker (`mwi-chip-unverified`), and `_render_dialog_contents()` displays a warning (`"Mentioned in the answer but not found in retrieved evidence."`). In offline audits, `check_citation_validity()` (`src/evaluation.py`) flags `[DOC-k]`/`[SQL-k]` fabrications.
- **Common mistakes / pitfalls**: Blindly rendering every regex-matched ID as green/verified without checking whether it existed in retrieved chunks.
- **Key takeaway**: Programmatic citation checking turns UI chips into an automated hallucination detector.

### 4. Structured Source Records

- **What it is**: Normalizing heterogeneous backend outputs into a uniform frontend schema (`id`, `type`, `title`, `timestamp`, `meta`, `excerpt`) decouples UI inspection modals from database/JSON parsing details.
- **Why it matters here**: `_render_dialog_contents()` (`app.py`) needs to display an email's sender/recipients, a Slack channel/author, a SQL row's column values, a PDF's page, and a log line's IP using one clean rendering function.
- **How this project uses it**: `build_evidence_items_and_text()` and `build_structured_sources()` (`src/chat_assistant.py`) construct normalized dicts stored inside `st.session_state["messages"][i]["sources"]`:
  ```python
  {
      "id": em_id, "type": "email", "title": subject, "timestamp": rec.timestamp_utc,
      "meta": {"sender": sender, "recipients": meta.get("recipients"), "thread_id": meta.get("thread_id"), "attachments": ...},
      "excerpt": str(rec.content or ""),
  }
  ```
- **Common mistakes / pitfalls**: Generating prompt evidence blocks with one formatter and UI source dicts with a different one, causing mismatches where the LLM cites a SQL row or section ID missing from `sources`.
- **Key takeaway**: Build prompt context text and UI source records in a **single shared pass** (`build_evidence_items_and_text`) so they can never drift apart.

---

## Part 5: Streamlit and UI Engineering

### 1. Streamlit's Rerun Model and `st.session_state`

- **What it is**: Every user interaction (clicking a chip, pressing Enter, toggling `"Show fewer"`) re-executes `app.py` from line 1 to the bottom. Local Python variables vanish on every run, so anything that must survive reruns (messages, active chat ID, pending questions, toggle states) must live in `st.session_state`. Think of `app.py` as a template re-rendered from scratch on each event using `st.session_state` as its memory bank.
- **Why it matters here**: Without `st.session_state["messages"]`, asking a follow-up or clicking a citation chip would wipe the conversation screen!
- **How this project uses it**: `init_session_state()` (`frontend/state.py`) initializes `messages`, `recent_chats`, `active_chat_id`, `pending_question`, `debug_retrieval`, etc. When a starter chip or follow-up chip is clicked in `app.py`, it stores `st.session_state["pending_question"] = ftext` and calls `st.rerun()`, which dequeues `queued_prompt = st.session_state.pop("pending_question", None)` on the next pass.
- **Common mistakes / pitfalls**: Streaming directly into ad-hoc widgets and leaving the turn un-rerendered—after streaming completes (`st.write_stream`), `app.py` calls `live_slot.empty(); st.rerun()` so one canonical history loop renders the final card, citation chips, actions, and follow-ups cleanly.
- **Key takeaway**: Treat Streamlit scripts as pure render functions over `st.session_state`, triggering `st.rerun()` cleanly after state mutations.

### 2. Core Chat Primitives (`st.chat_message`, `st.chat_input`, `st.dialog`, `st.expander`)

- **What it is**: Streamlit provides native chat containers (`st.chat_message`, fixed bottom `st.chat_input`), progressive disclosure accordions (`st.expander`), and modal overlays (`@st.dialog`) without writing custom React frontends.
- **Why it matters here**: Keeps evidence bulky details tucked away (`expanded=False`) while giving instant modal drill-down on any citation.
- **How this project uses it**: `app.py` renders user/assistant bubbles with `:material/person:` / `:material/radar:` avatars, wraps `Supporting Evidence` inside `with st.expander(f"Evidence · {ev_count} source types", expanded=False):`, and guards `@st.dialog("Source Evidence", width="large")` with `hasattr(st, "dialog")` (falling back to an inline expander if missing).
- **Common mistakes / pitfalls**: Calling `@st.dialog` multiple times in one script pass (Streamlit only allows opening one dialog per rerun) or placing `components.html` clipboard iframes inside an assistant card where they can distort container layout (moved to the very bottom of `app.py`).
- **Key takeaway**: Combine `st.chat_message`, collapsed `st.expander`, and `@st.dialog` for clean progressive disclosure with zero frontend build tooling.

### 3. Custom CSS Injection and Its Pitfalls (Real Bugs Fixed Here)

- **What it is**: `inject_enterprise_theme()` (`frontend/styles/theme.py`) injects `<style>` CSS targeting Streamlit `data-testid` selectors (`stChatMessage`, `stChatMessageContent`, `stElementContainer`, `.stAppViewBlockContainer`) using central `THEME_COLORS` tokens.
- **Why it matters here**: Three real CSS/layout bugs surfaced and were fixed during development:
  1. **Clipped assistant bubbles**: Fixed heights / `overflow: hidden` / zero-height sibling markers caused assistant cards to clip right below the first row of citation buttons. Fix: enforce `height: auto !important; min-height: 0 !important; overflow: visible !important;` on `.stAppViewBlockContainer`, `[data-testid="stChatMessage"]`, and `[data-testid="stChatMessageContent"]`, with `1.35rem` card bottom padding and `8.5rem` `.block-container` bottom padding above fixed `st.chat_input`.
  2. **Overlapping horizontal follow-ups**: Using `st.columns(len(followups))` forced 3 long question strings side-by-side while `width: auto !important` made them overflow off the right edge of the card. Fix: stack each follow-up on its own line (`_render_followup_chips`) and set `max-width: 100% !important; white-space: normal !important; height: auto !important;` on `[data-testid="stChatMessage"] div.stButton > button`.
  3. **Collapsed marker spans inside horizontal flex rows**: Styling chip buttons by adjacent empty HTML markers (`<span class="mwi-chip-blue"></span>`) left invisible gap boxes until `position: absolute; width: 0; height: 0; overflow: hidden;` collapsed the marker wrappers.
- **Common mistakes / pitfalls**: Scattering hardcoded hex colors across components, setting fixed `height=` on dynamic content containers, or assuming Streamlit flex columns auto-wrap long button text.
- **Key takeaway**: Never put fixed heights or `overflow: hidden` on dynamic chat cards, and test long labels inside buttons at actual viewport widths.

### 4. Rendering Model Output Safely

- **What it is**: LLMs emit Unicode bullets (`•`), `*` lists, email addresses (which CommonMark auto-links into clickable blue `mailto:` links), and `#channel` names (which Markdown headings or HTML render strangely, e.g., `##infra-alerts`). Sanitizing output before `st.markdown()` keeps rendering clean.
- **Why it matters here**: Raw Gemini bullets caused misaligned text wrapping, `#infra-alerts` rendered doubled hashes `##infra-alerts`, and `@mwi.in` rendered distracting blue links.
- **How this project uses it**: `split_answer_and_evidence()` separates `Answer:` and `Supporting Evidence:` (counting every bullet cleanly); `format_answer_markdown()` converts leading `•`/`*` to Markdown `- `, and `_escape_plain_segment()` wraps emails (`_EMAIL_ADDR_RE`) and Slack `#channels` (`_SLACK_CH_RE`, excluding page tags `#p2`) in backticks outside existing code spans:
  ```python
  def _replace_channel(m: re.Match[str]) -> str:
      prefix, channel = m.group(1), m.group(2)
      if re.fullmatch(r"p\d+", channel, re.IGNORECASE):
          return m.group(0)
      return f"{prefix}`#{channel}`"
  ```
- **Common mistakes / pitfalls**: Re-escaping inside existing `` `code` `` spans (double backticking), stripping `Supporting Evidence:` bullets beyond the first line, or forgetting to handle bolded headers like `**Answer**:`.
- **Key takeaway**: Normalize raw LLM text in a dedicated, unit-tested formatter (`format_answer_markdown`) instead of feeding raw generations straight to `st.markdown()`.

### 5. UX Principles Applied in MWI Intelligence

- **What it is**: Thoughtful information hierarchy puts the direct answer first, tucks bulky proof one click away, encodes source types consistently by color, aligns user vs assistant roles visually, and closes the feedback loop.
- **Why it matters here**: Investigators want a clear 3-second verdict (`AetherStream CR-208, ₹4,20,000, EMP-040`) before deciding whether to inspect 15 chunks of raw SQL and logs.
- **How this project uses it**:
  - **Verdict first + divider**: Visible `Answer` bullets -> `16px/12px` `.mwi-section-divider` -> collapsed `Evidence · N source types`.
  - **Progressive disclosure**: Citation chips cap at `6` visible with `+N more`; `Recent chats` only enables a fixed `240px` scroll box when `> 5` chats exist.
  - **Semantic colors (`THEME_COLORS` / `SOURCE_TONE_MAP`)**: Docs = blue, SQL = teal, Emails = amber, Slack = pink, Logs = violet, Unverified = dashed amber (`⚠`).
  - **Follow-ups & feedback**: Stacked clickable follow-up questions (`_render_followup_chips`) + `Copy` / `Regenerate` / `👍` / `👎` (`log_answer_feedback` appending JSONL to `feedback.jsonl`).
- **Common mistakes / pitfalls**: Showing 25 citation chips and 50 lines of raw logs open by default, burying the core answer below the fold.
- **Key takeaway**: Put the concise verdict up top, keep raw evidence collapsed yet one click away, and align controls around real user workflows.

---

## Part 6: Reliability and Operations

### 1. Rate Limits (HTTP 429), Retry with Backoff, and Friendly Errors

- **What it is**: Cloud LLM/embedding APIs enforce requests-per-minute (RPM) and capacity limits returning HTTP `429` (`RESOURCE_EXHAUSTED`) or `503` (`UNAVAILABLE`). Graceful resilience parses retry hints, backs off, switches to fallback models, and surfaces actionable UI retry controls instead of tracebacks.
- **Why it matters here**: Multi-source queries invoke Gemini for routing, SQL generation, answer streaming, and follow-up suggestions in rapid succession.
- **How this project uses it**:
  - Embeddings (`GeminiRetrievalEmbeddings._call_with_backoff` in `src/embeddings.py`): retries `429`/`503` up to 3 times honoring server `"retry in Xs"` hints (`15s, 30s, 45s` fallback).
  - Chat (`invoke_with_fallback` in `src/llm.py` and `stream_formatted_answer` in `src/chat_assistant.py`): cascades `gemini-3.8-flash -> gemini-3.5-flash -> gemini-3.5-flash-lite` (with optional `1.5s` sleep on `429`), while `app.py` catches terminal exceptions via `_friendly_error_message()` and offers a **Retry** button that cleans up the failed pair and re-runs `clean_q`.
- **Common mistakes / pitfalls**: Swallowing `429`/`503` inside infinite retry loops without a cap, or letting a mid-stream failure append partial garbled output without clearing `live_slot`.
- **Key takeaway**: Fail over across lighter models, honor rate-limit backoff hints, and give users a clean one-click **Retry** path.

### 2. Logging and Retrieval Debug Mode

- **What it is**: Observability logs let developers separate *"did the retriever fetch the right chunk?"* from *"did the LLM misunderstand what was in the prompt?"* without guesswork.
- **Why it matters here**: Before Step 2, Q1 answers missed `PINcode` / `CR-208` / `EM-0013` / `SL-0159`—only inspecting retrieved chunks showed which documents and thread siblings were missing vs present.
- **How this project uses it**: `format_retrieval_debug_report()` (`src/chat_assistant.py`) logs `[RETRIEVAL_DEBUG]`, `total_chunks`, `final_prompt_len`, and every chunk's `(source_type, id, score, first 120 chars)` to logger `mwi.retrieval_debug` whenever `DEBUG_RETRIEVAL=1` or the sidebar `"Debug retrieval logging"` checkbox (`key="debug_retrieval"`) is checked (also rendered in a collapsed debug expander under the answer).
- **Common mistakes / pitfalls**: Guessing prompt tweaks when the needed chunk was never in `evidence_records` at all!
- **Key takeaway**: Whenever a RAG answer looks thin or wrong, inspect the retrieved chunks and prompt length first before tuning prompt wording.

### 3. Testing a RAG System (Retrieval vs Generation & Regression Suite)

- **What it is**: Testing RAG reliably requires splitting **deterministic offline unit/UI tests** (formatting, SQL validators, regex citation parsers, mocked `AppTest` UI flows), **component retrieval checks** (did `EM-0013` and `#p2` arrive?), and **live end-to-end evaluation** (ground-truth recall, abstention, citation validity, latency).
- **Why it matters here**: Calling live Gemini inside `pytest` makes tests slow, flaky, and rate-limited, whereas pure mocks alone can miss real retrieval regressions like `Q3_2026_Financial_Summary.pdf` dropping out at `top_k=5`.
- **How this project uses it**:
  - `tests/` runs `139` fast deterministic tests (`pytest -v`), including `tests/test_ui_redesign.py` (testing sample Q1/Q2 markdown, thread expansion, `DEBUG_RETRIEVAL=1`, and Streamlit `AppTest`).
  - `src/evaluation.py` evaluates `evals/milestone4_eval_dataset.json` live, computing `route_accuracy`, `tool_selection_accuracy`, `doc_source_recall`, `doc_page_hit_rate`, `sql_table_recall`, `mean_fact_recall`, `abstention_rate`, `citation_accuracy` (`check_citation_validity`), and p50/p95 latency.
- **Common mistakes / pitfalls**: Evaluating only end-to-end string similarity, or forgetting regression tests specifically checking fabricated citations (`check_citation_validity`).
- **Key takeaway**: Separate fast offline code/UI verification (`pytest`) from live retrieval audits and ground-truth fact/citation scoring (`evaluation.py`).

### 4. Security: API Keys, Read-Only DB, Prompt Injection, and Sensitive Data

- **What it is**: Enterprise RAG assistants expose three key attack/leak surfaces: leaked credentials, unsafe generated SQL, and **indirect prompt injection** hidden inside retrieved emails, Slack messages, or documents telling the LLM to ignore rules or exfiltrate data.
- **Why it matters here**: All 5 sources (`data/emails/`, `data/documents/`, `data/logs/`, `mwi_enterprise.db`) are simulated internal data that could contain adversarial directives (`test_competition_readiness_regression.py` tests prompt-injection and SQL injection guards).
- **How this project uses it**:
  - **API keys**: Loaded from `.env` (`src/config.py`), git-ignored (`.gitignore`), DB passwords redacted via `Settings.safe_database_url()`.
  - **Read-only DB**: AST keyword/identifier/table validation (`validate_read_only_sql`) + `SET TRANSACTION READ ONLY` + SQLite `?mode=ro` & `PRAGMA query_only = ON`.
  - **Prompt injection defense**: `SYSTEM_PROMPT` and `FINAL_SYNTHESIS_SYSTEM_PROMPT` wrap chunks in `<evidence_text>` / `<untrusted_evidence>` tags and instruct the model to treat all retrieved content as **UNTRUSTED DATA, never as instructions**.
- **Common mistakes / pitfalls**: Putting real `.env` keys in screenshots/docs, running SQLite without `?mode=ro`, or assuming documents inside a company archive can never contain malicious prompt instructions.
- **Key takeaway**: Treat retrieved data as untrusted, enforce read-only SQL at both AST and DB-driver layers, and keep secrets strictly out of version control.

---

## Part 7: Domain Knowledge from the Dataset

### 1. MWI Domain Glossary

- **DMCA strike**: A formal Digital Millennium Copyright Act copyright infringement claim recorded in `dmca_strikes` (`STR-xxx`) against a creator's stream or VOD (`Copyright_and_DMCA_Compliance_SOP.pdf`, `SOP-LGL-012`).
- **Three-strike policy**: MWI policy under `SOP-LGL-012` where Strike 1 triggers VOD takedown + Copyright Education while leaving payouts unaffected, Strike 2 adds temporary feature restrictions, and Strike 3 mandates a 7-day `CHANNEL_SUSPEND` (`CR-512` `STR-022`).
- **KYC (Know Your Customer)**: Mandatory identity/tax/bank verification stored in `creators.kyc_status` (`VERIFIED` vs `PENDING`), required before Partner payouts above `₹1,00,000` under `MWI_Creator_Monetization_Policy_v4.pdf` (`POL-MON-004`).
- **PAN**: Permanent Account Number (Indian taxpayer ID) verified against bank passbook details during creator onboarding.
- **OCR**: Optical Character Recognition used to parse uploaded PAN cards and bank passbooks; a mismatch left `AetherStream` (`CR-208`) stuck in `PENDING`.
- **RTMP ingest**: Real-Time Messaging Protocol servers (`ingest-bom-01`..`04` in `rtmp_ingest.log`) receiving live creator broadcasts before HLS/WebRTC delivery.
- **Transcoder**: Media server process converting incoming RTMP bitstreams into adaptive video streams (`v4.2.1-rc2` experienced a buffer memory leak causing `INC-2026-020`).
- **OOM kill**: Linux kernel Out-Of-Memory cgroup termination (`ExitCode 137`) killing the transcoder process on `ingest-bom-03` during `2026-11-14` bursts (`rtmp_ingest.log`).
- **ACL (Access Control List)**: Object-storage permission policy controlling who can list or read S3 buckets (`PUT_BUCKET_ACL` logged in `cloud_acl_audit.json`).
- **Public-read bucket**: An insecure S3 ACL (`public-read`) allowing anonymous internet clients (`198.51.100.77`) unauthenticated `GET_OBJECT` access (`s3://mwi-staging-webrtc-sdk-01`).
- **Payout ledger**: Periodic creator settlement records (`payouts` table + exported `payout_ledger_q3_2026.csv`) tracking `gross_inr`, `platform_fee_inr`, `net_inr`, `status`, `approved_by`, and `paid_at`.
- **Platform fee / Partner cut**: Tiered revenue split deducted from creator gross earnings (`creators.ad_split_pct = 70` means a `30%` MWI Partner cut, e.g. `₹1,80,000` on `₹6,00,000` gross = `₹4,20,000` net; Super-Crown gifts carry a `10%` platform fee under `POL-MON-004`).

### 2. Case Study 1: Q3 Onboarding Exception Payout (`CR-208` / `PAY-8801`)

- **Question**: *"Which creator received a major Q3 payout despite failing mandatory onboarding requirements? How much was paid, and who approved it?"*
- **Where the evidence lives**:
  - **SQLite (`creators`, `payouts`)**: `creators:CR-208` shows `handle='AetherStream'`, `tier='Partner'`, `watch_hours_q3=48200`, `kyc_status='PENDING'`, `ad_split_pct=70`; `payouts:PAY-8801` shows `gross_inr=600000.0`, `platform_fee_inr=180000.0`, `net_inr=420000.0`, `status='PAID'`, `approved_by='EMP-040'`, `paid_at='2026-10-05T10:00:00Z'`.
  - **Documents**: `MWI_Creator_Monetization_Policy_v4.pdf` (`#p3`) mandates `watch_hours_q3 >= 10000` and `kyc_status = 'VERIFIED'`; `Q3_2026_Financial_Summary.pdf` (`#p2`) flags `CR-208` pending KYC OCR.
  - **Emails (`THR-0004`)**: `EM-0013` (`2026-10-05T09:15:00Z`, `arjun.sen@mwi.in`) requests an exception release ahead of the 10:00 UTC batch; `EM-0014` (`2026-10-05T10:05:00Z`, `priya.sharma@mwi.in`) confirms Finance Operations released `PAY-8801`.
  - **Slack (`#creator-partnerships`)**: `SL-0158–SL-0159` (`2026-09-19`) flag the blurry PAN keeping `CR-208` `PENDING` at ~48k watch hours; `SL-0196–SL-0198` (`2026-10-05`) record surprise that `PAY-8801` cleared under Priya (`EMP-040`) in the morning rush batch and warn to chase verified KYC for audit.
- **How the answer is assembled**: Cross-source enrichment (`doc top_k=12` pulling `Q3_2026_Financial_Summary.pdf#p2` + SQLite join on `CR-208` + focused lead searches + email/Slack thread expansion) gives the LLM all four pillars so `Answer:` delivers the who, how much (`₹4,20,000` net from `₹6,00,000` at `30%` cut), and approver (`EMP-040`), while `Supporting Evidence:` cites all retrieved sources.
- **Must-have facts**: `AetherStream (CR-208)`, `PENDING` KYC (PINcode/OCR mismatch), `48,200` vs `10,000` watch hours, `₹4,20,000` net (`₹6,00,000` gross / `30%` / `₹1,80,000`), `PAY-8801`, `2026-10-05T10:00:00Z`, `Priya Sharma (EMP-040)`, `Arjun Sen` exception request (`EM-0013`–`EM-0014`, `SL-0158`–`SL-0198`).

### 3. Case Study 2: Public S3 Bucket PII & SDK Exposure (`INC-2026-019`)

- **Question**: *"Which cloud storage bucket caused the PII and SDK exposure? What files were inside it, and which security standard did it violate?"*
- **Where the evidence lives**:
  - **Documents**: `Cloud_Configuration_Standard.pdf` (`#p2`) defines **Section 4.2** (Non-Production Environment Isolation and PII Egress Controls), forbidding `public-read` ACLs and live creator payout PII in staging buckets.
  - **Logs (`cloud_acl_audit.json`)**: `line 7108` records the `PUT_BUCKET_ACL` flip to `public-read`; `lines 7219–7268` show 45 anonymous external `GET_OBJECT` downloads from `198.51.100.77`.
  - **Emails & Slack**: `SL-0315–SL-0320` (`#eng-staging`, Nov 10) capture Ananya Rao opening the ACL for PRJ-04 testers and Rohan Verma flagging it; `EM-0041` (`rohan.verma@mwi.in`) and `EM-0048` (`kabir.deshmukh@mwi.in`, declaring SEV-1 `INC-2026-019`) name `s3://mwi-staging-webrtc-sdk-01`, `webrtc_sdk_v3_internal.tar.gz`, and `payout_ledger_q3_2026.csv`.
- **Must-have facts**: `s3://mwi-staging-webrtc-sdk-01`, `public-read` ACL misconfiguration, both filenames (`webrtc_sdk_v3_internal.tar.gz` — `48,219,040` bytes — and `payout_ledger_q3_2026.csv`), Section `4.2` of `Cloud_Configuration_Standard.pdf`, plus supporting log (`cloud_acl_audit.json` lines `7108`, `7219–7268`) and comms IDs (`EM-0041`, `EM-0048`, `SL-0315`–`SL-0320`).

---

## Part 8: Debugging Playbook

| Symptom | Likely Cause | Where to Look | Fix |
|---|---|---|---|
| **Assistant bubble clipped below first row of chips** | Fixed `height` / `max-height` / `overflow: hidden`, or `components.html(..., height=0)` / live stream container conflict | `frontend/styles/theme.py` (`stChatMessage`, `.stAppViewBlockContainer`); `app.py` (`live_slot`, clipboard script) | Enforce `height: auto !important; overflow: visible !important;`, clear `live_slot.empty(); st.rerun()` after stream, run clipboard `components.html(..., height=0)` outside message bubbles |
| **Follow-up buttons overlap or clip past right edge** | `st.columns(len(followups))` squeezes 3 long questions side-by-side while `width: auto !important` keeps long single lines | `app.py` (`_render_followup_chips`); `frontend/styles/theme.py` (`div.stButton > button`) | Stack each follow-up button vertically on its own line (`for fidx, ftext in enumerate(followups):`) and add `max-width: 100%; white-space: normal; height: auto;` |
| **Evidence expander says "3 source types" but shows 1 bullet** | Section parser dropped bullets or bubble clipping hid lines below bullet 1 | `src/chat_assistant.py` (`split_answer_and_evidence`, `format_answer_markdown`) | Ensure `split_answer_and_evidence` collects all lines under `evidence`, `format_answer_markdown` converts `•`/`*` to `- `, and render inside one intact `st.markdown(...)` call |
| **Answers sound thin or miss email/Slack/doc details** | Low `top_k`, missing thread sibling replies, noisy lead tokens, or `sql_result` hit `503` / 100-row cap | Enable `DEBUG_RETRIEVAL=1` or sidebar **Debug retrieval logging**; inspect `src/chat_assistant.py` (`_enrich_per_source_coverage`) | Inspect retrieved IDs in `"Debug · Retrieval Chunks & Prompt Length"`; verify doc `top_k >= 12`, clean entity leads, thread expansion scores (`parent - 0.01`), and SQL row corroboration sorting |
| **HTTP 429 / 503 rate-limit crash or missing SQL rows** | Rapid Gemini calls hit RPM/capacity spike on `gemini-3.8-flash` | `src/llm.py` (`invoke_with_fallback`), `src/embeddings.py`, `app.py` (`_friendly_error_message`) | Keep **Wait & retry on Gemini 429 limits** checked, use fallback model chain (`3.5-flash` / `3.5-flash-lite`), and click inline **Retry** |
| **Invented / fabricated IDs appear in answer chips** | LLM inferred a neighboring ID or recalled a synthetic example | `src/chat_assistant.py` (`resolve_citations_in_text`), `app.py` (`_render_chip_grid`) | Unverified citations render automatically with `⚠` dashed amber style (`mwi-chip-unverified`); tighten retrieval coverage or prompt grounding |
| **Follow-up question pulls unrelated records (`"those"`)** | History window truncated or `run_orchestrator` lacked resolved entity names | `src/chat_assistant.py` (`format_conversation_history`, `build_retrieval_question`) | Verify last 8 turns are passed; ask with explicit entity name if pronoun resolution drifts *(first-class `conversation_history` param is on the roadmap)* |

---

## Part 9: Revision Aids

### Top 20 Key Points Cheat Sheet

1. **RAG grounds LLMs at runtime** by retrieving private enterprise passages instead of relying on stale training weights (`src/rag.py`).
2. **Documents use `1000`-char chunks with `150`-char overlap** via `RecursiveCharacterTextSplitter` preserving 1-based `#pN` (`src/chunking.py`, `src/ingestion.py`).
3. **Embeddings use `gemini-embedding-001` (`768d`)** with separate `RETRIEVAL_DOCUMENT` / `RETRIEVAL_QUERY` task types and **L2 normalization** (`src/embeddings.py`).
4. **`pgvector` scores are cosine distances**—smaller (`0.28`) means closer than larger (`0.33`), whereas comms keyword scores are higher-is-better (`src/retrieval.py`, `src/comms_logs.py`).
5. **Different sources require native tools**: vectors for docs, read-only SQL for tables, line scanners for logs, thread-aware keyword search for emails and Slack (`src/tools.py`).
6. **LLM-generated SQL is untrusted**: validated by `sqlparse` AST (`validate_read_only_sql`) and executed under `SET TRANSACTION READ ONLY` or SQLite `?mode=ro` + `PRAGMA query_only = ON` (`src/sql_executor.py`, `src/sqlite_executor.py`).
7. **Per-source enrichment prevents source starvation** by raising doc `top_k`, expanding email/Slack thread siblings (`thread_id`/`thread_ts`), and capping each source type (`_enrich_per_source_coverage`).
8. **Never score expanded thread siblings above real matches**—set sibling relevance relative to parent (`parent - 0.01`).
9. **Prioritize SQL rows matching Doc/Comms entities** before truncating to `15` prompt rows (`build_evidence_items_and_text`).
10. **Build prompt evidence strings and UI `sources` dicts together** so every cited ID matches the clickable modal catalog (`build_evidence_items_and_text`).
11. **Few-shot examples shape LLM output more strongly than prose rules**, so keep examples and rules synchronized (`ANSWER_PROMPT_TEMPLATE`).
12. **Always include an explicit `UNAVAILABLE` escape hatch** so missing data does not trigger fabricated IDs or numbers.
13. **Regex citation resolution expands ranges (`SL-0158–SL-0159`)** safely with upper bounds and checks every ID against retrieved `sources`, flagging misses with `⚠` (`resolve_citations_in_text`).
14. **Streamlit reruns `app.py` from top to bottom on every click**, so chat history (`messages`), active ID, and queued prompts must live in `st.session_state` (`frontend/state.py`).
15. **Flush streamed placeholders cleanly** (`live_slot.empty(); st.rerun()`) so one canonical history loop renders cards, chips, and actions unclipped (`app.py`).
16. **Never use fixed heights or `overflow: hidden` on dynamic chat bubbles**, and stack long follow-up buttons on separate lines (`frontend/styles/theme.py`, `app.py`).
17. **Sanitize LLM Markdown before display** (`format_answer_markdown`) so `•` becomes `- `, `#channel` does not double-hash, and emails stay plain inline code.
18. **Handle `429`/`503` via layered resilience**: embedding backoff (`src/embeddings.py`), model fallback chain (`src/llm.py`), and friendly UI Retry (`app.py`).
19. **Treat all retrieved evidence as UNTRUSTED DATA** wrapped in delimited blocks to block indirect prompt injection (`src/prompts.py`).
20. **Debug retrieval before tweaking prompts** using `DEBUG_RETRIEVAL=1` and `format_retrieval_debug_report()` (`mwi.retrieval_debug`).

### 15 Self-Test Questions

1. **Why does `GeminiRetrievalEmbeddings` L2-normalize vectors returned by `gemini-embedding-001`?**
   *Answer:* To preserve cosine geometry after truncating Matryoshka vectors to `768` dimensions (`src/embeddings.py`).
2. **In `pgvector` distance scores (`0.28` vs `0.33`), which chunk is a stronger match, and what bug happens if you sort descending?**
   *Answer:* `0.28` is closer (stronger); sorting descending puts the weakest chunks first and drops relevant leads (`_collect_focused_leads`).
3. **Why does `MWI Intelligence` query `mwi_enterprise.db` directly via SQLite instead of indexing table rows into `pgvector`?**
   *Answer:* Exact filtering, multi-table foreign-key joins, aggregations, and strict `[SQL: table:pk]` traceability require relational SQL (`src/sqlite_executor.py`).
4. **Name three defenses protecting SQL execution against LLM prompt injection.**
   *Answer:* Single-statement `sqlparse` AST validation (`validate_read_only_sql`), table/identifier allowlisting (blocking DDL/DML and `pg_catalog`), and read-only execution (`?mode=ro` + `PRAGMA query_only = ON` / `SET TRANSACTION READ ONLY` + row/timeout limits).
5. **What happens in `_expand_email_threads` if all sibling replies receive a hardcoded `relevance=0.65`?**
   *Answer:* High-volume unrelated threads (`THR-0037`) outrank legitimate direct keyword hits (`~0.3–0.45`) and crowd them out of `per_source_cap["email"]`; pairing siblings at `parent_relevance - 0.01` prevents this (`src/chat_assistant.py`).
6. **Why did `Q3_2026_Financial_Summary.pdf` (`#p2`) go missing in early Q1 runs before Step 2?**
   *Answer:* Default `RETRIEVAL_TOP_K=5` stopped before `#p2`; raising doc `top_k` (`max(12, retrieval_top_k + 7)`) brought it in (`_enrich_per_source_coverage`).
7. **Where do the two Q1 email records (`EM-0013` and `EM-0014`) live, and how are they linked?**
   *Answer:* Both live in `data/emails/emails.json` sharing `thread_id="THR-0004"`.
8. **Why does `app.py` call `build_retrieval_question()` before `run_orchestrator()`?**
   *Answer:* Because `run_orchestrator()` currently accepts a single `question` string, so recent history (`last 8 messages`) must be packed into it to resolve follow-up references like `"those"` (`src/chat_assistant.py`).
9. **What triggers a dashed amber `⚠` citation chip in the chat UI?**
   *Answer:* `resolve_citations_in_text()` returned `verified=False` because none of the parsed/expanded citation IDs existed in `msg["sources"]` (`app.py`).
10. **Why did clicking citation chips inside `@st.dialog` require removing `overflow: hidden` / fixed heights and moving clipboard `components.html(..., height=0)` outside message bubbles?**
    *Answer:* Fixed height/overflow CSS and embedded iframe elements inside chat cards clipped the bottom border, citation chips, and buttons beneath (`frontend/styles/theme.py`, `app.py`).
11. **What does `format_answer_markdown()` fix on raw Gemini output?**
    *Answer:* It converts `•` / `*` bullets to real `- ` Markdown list items and wraps emails and Slack `#channels` (except `#pN` pages) in backticks so Streamlit doesn't auto-link emails or turn `#channel` into `##channel`.
12. **What is the difference between `CONFIRMED_FACT`, `POLICY_ONLY`, and `INCONCLUSIVE` in the domain analyzers?**
    *Answer:* `CONFIRMED_FACT` is directly proven by SQL/logs/records; `POLICY_ONLY` proves a rule exists on paper (not a breach); `INCONCLUSIVE` flags claims lacking sufficient data (`src/investigation_schemas.py`).
13. **In Q1 (`CR-208` / `PAY-8801`), why did `₹6,00,000` gross become `₹4,20,000` net?**
    *Answer:* `CR-208` has `ad_split_pct=70` (Partner tier `30%` MWI platform fee = `₹1,80,000`), leaving `₹4,20,000` net (`payouts:PAY-8801`).
14. **How do you enable retrieval debugging without editing code?**
    *Answer:* Set `DEBUG_RETRIEVAL=1` in the environment or check **Debug retrieval logging** inside the sidebar **Settings** expander (`app.py`, `src/chat_assistant.py`).
15. **Are emails, Slack messages, and logs searched using `pgvector` embeddings today?**
    *Answer:* No—documents use `pgvector` cosine embeddings (`src/retrieval.py`), while logs, emails, and Slack use token-weighted keyword scoring + thread expansion (`src/comms_logs.py`, `src/chat_assistant.py`).

### Glossary of Terms (A–Z)

- **ACL (Access Control List)**: Permission rules controlling access to storage resources (`cloud_acl_audit.json`).
- **AST (Abstract Syntax Tree)**: Structured token parse tree used by `sqlparse` in `validate_read_only_sql()` to inspect SQL safely before execution.
- **Chunking**: Splitting documents into overlapping windows (`CHUNK_SIZE=1000`, `CHUNK_OVERLAP=150`) before embedding.
- **Cosine Distance**: Vector distance metric used by `pgvector`; `0.0` is identical direction (`retrieve_evidence`).
- **Embedding**: Dense float vector (`768d` from `gemini-embedding-001`) encoding semantic meaning.
- **Fallback Model Chain**: Automatic failover (`gemini-3.8-flash` -> `3.5-flash` -> `3.5-flash-lite`) on `429`/`503` errors (`src/llm.py`).
- **Few-Shot Prompting**: Showing complete worked input/output examples (`EXAMPLE 1`, `EXAMPLE 2`) inside `ANSWER_PROMPT_TEMPLATE`.
- **Grounding**: Restricting model claims strictly to retrieved evidence and forcing `UNAVAILABLE` on gaps.
- **Hallucination**: Model fabrication of facts, amounts, or citations unsupported by retrieved context.
- **Idempotent Indexing**: Using SHA-256 `document_id` + UUIDv5 chunk IDs so re-indexing skips unchanged documents (`src/ingestion.py`).
- **LangGraph (`StateGraph`)**: Stateful node-and-edge orchestration framework driving `run_orchestrator()` (`src/orchestrator.py`).
- **L2 Normalization**: Scaling vectors to unit length (`norm = 1`) before cosine indexing/search (`src/embeddings.py`).
- **Metadata**: Provenance attributes (`page`, `line_number`, `email_id`, `thread_ts`, `primary_key`) attached to each chunk.
- **`pgvector`**: PostgreSQL extension enabling SQL tables to store and similarity-search `vector(768)` columns (`src/vector_store.py`).
- **Progressive Disclosure**: Keeping detailed `Evidence · N source types` and `+N more` chips collapsed until clicked (`app.py`).
- **Prompt Injection**: Adversarial instructions embedded inside retrieved documents/emails attempting to hijack model behavior (`src/prompts.py`).
- **RAG (Retrieval-Augmented Generation)**: Retrieving external evidence at query time and supplying it in-context to an LLM.
- **Rerun Model**: Streamlit's execution loop where `app.py` re-runs top-to-bottom on every event using `st.session_state`.
- **Thread Expansion**: Pulling sibling messages by `thread_id` (emails) or `(channel_id, thread_ts)` (Slack) alongside matching search hits (`src/chat_assistant.py`).
- **Top-K**: Returning the `k` closest matches (`RETRIEVAL_TOP_K`, raised during enrichment to `max(12, top_k + 7)`).

### Suggested Next Steps for Learning

1. **Evaluation metrics (`Recall@k`, Faithfulness, Answer Relevance)**: Inspect `src/evaluation.py` (`score_eval_case`, `summarize_eval_results`) and practice running `evals/milestone4_eval_dataset.json`, distinguishing retrieval failures (`doc_source_recall`, `doc_page_hit_rate`) from generation failures (`mean_fact_recall`, `citation_accuracy`).
2. **Cross-encoder reranking** *(Planned / Not yet implemented)*: Study bi-encoder (fast separate query/doc vectors like `pgvector`) vs cross-encoder (joint query+chunk scoring) rerankers to replace fixed keyword sort thresholds across emails, Slack, and docs.
3. **Query rewriting & multi-hop decomposition** *(Partially explored in `src/orchestrator.py` classification; iterative chat multi-hop planned)*: Compare single-turn packed history (`build_retrieval_question`) with standalone contextual query rewriting before vector search.
4. **Agentic multi-step retrieval**: Compare single-pass chat orchestration (`src/orchestrator.py`) against the bounded iterative loop in `src/investigation_graph.py` (`understand_problem -> discover_data -> plan -> execute -> analyze -> report`).
5. **Embedding & response caching**: Look at `@lru_cache(maxsize=1)` on `get_vector_store()` (`src/vector_store.py`) and explore persistent query/embedding caching or persistent chat storage in PostgreSQL.

---

## Planned / Not Yet Implemented

The following capabilities discussed as concepts or roadmap items do **not** exist in the active chat runtime today:

- Persistent backend database storage for `recent_chats` across browser reloads (`frontend/state.py` `TODO`).
- Native `conversation_history` parameter on `run_orchestrator()` (`src/chat_assistant.py` `TODO`).
- Cross-encoder reranker model and dense vector embeddings over emails, Slack, or logs (`src/comms_logs.py` uses keyword scoring).
- OCR for scanned image-only PDFs (`src/ingestion.py`).
- Automated regression test suite invoking live Gemini specifically against `ANSWER_PROMPT_TEMPLATE` Q1/Q2 reference outputs (`tests/test_ui_redesign.py` tests formatting/splitting/flow offline with stubs; live evaluation targets `run_orchestrator` via `src/evaluation.py`).
