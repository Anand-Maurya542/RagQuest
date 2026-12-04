# MWI Intelligence

A Streamlit-based, five-source RAG investigation assistant that answers business, financial, compliance, security, and infrastructure questions across documents, SQLite/PostgreSQL tables, system logs, corporate emails, and Slack archives with verified inline citations.

---

## Key Features

- **Five-source retrieval (`src/tools.py`, `src/orchestrator.py`, `src/chat_assistant.py`)**: Searches unstructured policy/postmortem documents (`pgvector`), relational business tables (`SQLite` read-only URI mode and PostgreSQL `biz` schema), operational/audit logs, emails + attachments, and Slack threads.
- **Single-page chat workspace (`app.py`)**: Maintains persistent conversation history across reloads (`src/chat_history.py` via SQLite `data/chat_history.db` + `?chat=<id>` URL restore), supports multi-turn follow-up questions (last 8 messages), supports inline document attachments via `st.chat_input` plus a collapsed **Upload documents** sidebar panel (`PDF`, `DOCX`, `TXT`, `MD`), Markdown transcript export, and 5 clickable starter questions.
- **Query/embedding caching & PII redaction (`src/embeddings.py`, `src/chat_assistant.py`, `src/privacy.py`)**: Bounded thread-safe LRU query-embedding cache (`cache_size=256`) and 30-minute retrieval/answer TTL cache (auto-invalidated on document uploads), plus configurable PII masking for emails, IPv4 addresses, Indian PAN IDs, phones, and bank account numbers across UI, citation modals, copies, exports, and `feedback.jsonl`.
- **Strict two-section answer format (`src/chat_assistant.py`)**: Separates direct **Answer** bullets from a collapsed **Supporting Evidence** expander (`Evidence · N source types`) separated by a visual divider.
- **Precise, regex-verified citations**: Formats citations per source (`filename #pN`, `table:ID`, `EM-xxxx`, `SL-xxxx`, `filename line N`) and verifies cited IDs against retrieved source records via `resolve_citations_in_text()`.
- **Clickable citation chips (Implemented)**: Renders compact, color-coded citation chips grouped by source type (`Docs`, `Database`, `Emails`, `Slack`, `Logs`) — showing the first 6 with a `+N more` toggle — plus dashed amber `⚠` badges for unverified citations. Clicking any chip opens `@st.dialog("Source Evidence")` (with an inline expander fallback) displaying normalized metadata and verbatim excerpts with a **Copy excerpt** button.
- **Follow-up suggestions, feedback logging, and fault tolerance**: Generates up to 3 grounded follow-up questions at `temperature=0.3` stacked on separate lines, supports **Copy** / **Regenerate** / **👍** / **👎** (`feedback.jsonl`), handles HTTP `429`/`503` errors via model fallback + friendly **Retry** button, and supports retrieval debugging (`DEBUG_RETRIEVAL=1` / sidebar toggle).
- **CLI diagnostics & legacy multi-tab modules**: Exposes Milestone 1–5 CLI checks via `main.py` (`health`, `index-docs`, `smoke`, `smoke-sql`, `smoke-m3`, `smoke-m5`); earlier Milestone 1–5 subpages (`frontend/pages/*`, `src/investigation_graph.py`) remain in the repository alongside `evals/` (`src/evaluation.py`).

---

## Architecture Diagram

```mermaid
flowchart LR
    Q["User Question\n(chat input / chip)"] --> H["History-Aware Query\n(build_retrieval_question)"]
    H --> R["5-Source Retrieval\n(retrieve_evidence_for_question ->\nrun_orchestrator + _enrich_per_source_coverage)"]
    R --> MR["Merge, Deduplicate &\nPer-Source Re-rank\n(docs/sql/emails/slack/logs)"]
    MR --> LE["Labeled Evidence Chunks\n(build_evidence_items_and_text /\nformat_evidence_chunks)"]
    LE --> PB["Prompt Builder\n(build_answer_prompt)"]
    PB --> LLM["Gemini Chat + Fallback\n(stream_formatted_answer)"]
    LLM --> FMT["Markdown & Citation Parser\n(split_answer_and_evidence,\nformat_answer_markdown,\nresolve_citations_in_text)"]
    FMT --> UI["Streamlit Chat UI (app.py)\nAnswer + Collapsed Evidence +\nClickable Chips + Follow-ups"]
```

When a user submits a question, `app.py` passes the last 8 non-error messages and the new question into `build_retrieval_question()`, which packs recent context into a single query string for `run_orchestrator()`. After LangGraph classifies and queries the five sources, `_enrich_per_source_coverage()` raises document `top_k`, runs direct + focused entity queries, expands email (`thread_id`) and Slack (`thread_ts`) sibling messages, deduplicates, and caps chunks per source. `build_evidence_items_and_text()` normalizes those chunks into structured source dicts and `[DOC]`/`[SQL]`/`[EMAIL]`/`[SLACK]`/`[LOG]` prompt blocks. `stream_formatted_answer()` streams Gemini (`gemini-3.8-flash` with automatic `429`/`503` failover), then `app.py` splits Answer vs. Supporting Evidence, safely formats bullets/emails/`#channels`, resolves clickable chips, and requests 3 follow-up questions.

---

## Tech Stack

| Component | Technology | Purpose |
|---|---|---|
| **Web UI** | Streamlit (`>=1.40`, `app.py`) | Dark-themed chat UI, `st.chat_message`, `st.chat_input`, `@st.dialog`, sidebar navigation |
| **Chat & Reasoning LLM** | Google Gemini (`gemini-3.8-flash`, fallbacks `gemini-3.5-flash`, `gemini-3.5-flash-lite`) via `langchain-google-genai` | Query routing, NL-to-SQL generation, streamed grounded answers, follow-up suggestions |
| **Embeddings** | Google `gemini-embedding-001` (`768` dims, L2-normalized) | `RETRIEVAL_DOCUMENT` / `RETRIEVAL_QUERY` dense embeddings for document RAG |
| **Vector Store** | PostgreSQL 16 + `pgvector` (`langchain-postgres` `PGVectorStore`, `docker-compose.yml`) | Stores `public.document_chunks` with metadata (`source`, `document_id`, `file_type`, `page`, `chunk_index`) |
| **Structured Database** | SQLite (`data/database/mwi_enterprise.db`, `?mode=ro` + `PRAGMA query_only`) & PostgreSQL `biz` schema | Read-only business queries checked by `sqlparse` AST validation (`src/sql_executor.py`, `src/sqlite_executor.py`) |
| **Workflow & Schemas** | LangGraph (`>=1.0`), LangChain Core (`>=1.0`), Pydantic (`>=2.7`) | Stateful multi-source orchestration (`StateGraph`) and validated schemas |
| **Document & Data Parsers** | `PyMuPDF`, `python-docx`, `openpyxl`, `pandas`, `sqlparse` | PDF page extraction, DOCX/XLSX/CSV parsing, SQL read-only AST verification |
| **Testing** | `pytest` (`>=8.0`) + Streamlit `AppTest` | Offline unit, regression, security, and UI test suite (`tests/`) |

---

## Project Structure

```text
business-ai-assistant/
├── app.py                              # Main Streamlit chat UI, citation modal, message actions, and sidebar
├── main.py                             # CLI entry point (health, index-docs, smoke, smoke-sql, smoke-m3, smoke-m5)
├── requirements.txt                    # Python package dependencies
├── docker-compose.yml                  # Local pgvector/pgvector:pg16 PostgreSQL container setup
├── .env.example                        # Environment variable template (API keys, DB URL, chunk/SQL/model settings)
├── .streamlit/config.toml              # Dark theme base colors (#0B0F17, #131823, Indigo #6366F1)
├── frontend/
│   ├── state.py                        # Session-state defaults and live 5-source health/inventory aggregator
│   ├── styles/theme.py                 # CSS injection, THEME_COLORS design tokens, SVG icons, status pills
│   ├── pages/                          # Earlier Milestone 1-5 tab helpers (preserved; helpers.py used by app.py)
│   └── components/                     # Earlier UI components (header, sidebar, source cards, execution tracker, results)
├── src/
│   ├── config.py                       # Settings dataclass, validation, and .env loader (get_settings)
│   ├── chat_assistant.py               # Chat prompt, retrieval enrichment, streaming, markdown formatter, citation resolver
│   ├── orchestrator.py                 # LangGraph 5-source router & execution graph (run_orchestrator)
│   ├── orchestrator_schemas.py         # Pydantic schemas for routing, SQL plans, chunks, and EvidenceRecord
│   ├── tools.py                        # Unified wrappers for search_documents, query_business_database, logs, emails, slack
│   ├── comms_logs.py                   # Keyword search & thread/line metadata extractors for logs, emails, and Slack
│   ├── vector_store.py                 # PostgreSQL pgvector health checks, schema checks, and PGVectorStore factory
│   ├── ingestion.py                    # PDF/DOCX/TXT/MD text extraction and idempotent UUIDv5/SHA-256 indexing
│   ├── chunking.py                     # RecursiveCharacterTextSplitter preserving chunk_index and metadata
│   ├── embeddings.py                   # L2-normalized Gemini embeddings with 429/503 exponential backoff
│   ├── retrieval.py                    # pgvector Top-K similarity search returning EvidenceItem records
│   ├── rag.py                          # Standalone Milestone 1 document QA helper (answer_question)
│   ├── sql_executor.py                 # sqlparse AST validator and read-only PostgreSQL executor
│   ├── sqlite_executor.py              # Read-only SQLite URI (?mode=ro) executor emitting [SQL: table:pk] citations
│   ├── sql_qa.py                       # NL-to-SQL structured plan generator and summarizer
│   ├── sql_schema.py                   # PostgreSQL biz schema inspector and prompt formatter
│   ├── structured_ingestion.py         # CSV/XLSX/SQLite loader into PostgreSQL biz schema
│   ├── prompts.py                      # System/human prompts for Doc RAG, SQL QA, Orchestrator, and Investigations
│   ├── llm.py                          # ChatGoogleGenerativeAI factory and 429/503 model fallback chain
│   ├── models.py                       # Frozen dataclasses (EvidenceItem, RagResponse, SqlAnswerResult, etc.)
│   ├── evaluation.py                   # Milestone 4 live evaluator scoring route, recall, citations, latency
│   ├── evidence_analysis.py            # Deterministic numeric scope comparisons and citation normalization
│   ├── investigation_graph.py          # Autonomous iterative Milestone 5 StateGraph (CLI / legacy workspace)
│   └── *_analysis.py / analytics.py    # Domain-specific deterministic analyzers (security, fraud, infra, financial, dmca)
├── data/
│   ├── documents/                      # 30 enterprise PDF/DOCX/MD/TXT corpus files
│   ├── database/mwi_enterprise.db      # SQLite enterprise database (11 tables, 3,299 rows)
│   ├── logs/                           # 6 operational/audit log files (48,000 data records)
│   ├── emails/                         # emails.json (200 emails) + attachments/ (2 files)
│   ├── slack/                          # messages.json (650 msgs), channels.json (7), users.json (60)
│   └── sample/                         # sample_creator_payouts.csv sample dataset
├── response/                           # Captured Q1-Q5 investigation response screenshots (response/README.md)
├── evals/                              # milestone4_eval_dataset.json and latest_eval_results.json
└── tests/                              # 26 pytest modules (139 tests) covering unit, domain, SQL safety, and UI checks
```

---

## Data Sources

Dataset time window: `2026-07-01T00:00:00Z` to `2026-11-25T23:59:59Z` (UTC, currency `INR` / `₹`).

| Source | Format & Path | Dataset Size | How Indexed / Queried |
|---|---|---|---|
| **Documents** | `.pdf`, `.docx`, `.md`, `.txt` in `data/documents/` | **30** files → **278** indexed chunks | Parsed via `PyMuPDF` (preserving 1-based `#pN`), `python-docx`, UTF-8 text; split (`1000`/`150`) and embedded (`768d`) into PostgreSQL `public.document_chunks` (`pgvector`); queried via cosine distance + raised `top_k` enrichment. |
| **SQL Database** | SQLite in `data/database/mwi_enterprise.db` | **11** tables, **3,299** rows (`creators` 120, `payouts` 300, `transactions` 2,500, `employees` 60, `agencies` 12, `dmca_strikes` 25, `fraud_overrides` 15, `incidents` 12, `projects` 15, `channel_status` 120, `role_permissions` 120) | Gemini generates a structured `SqlGenerationPlan`, validated by `validate_read_only_sql()` (`sqlparse` AST + table allowlist), executed via `file:...?mode=ro` + `PRAGMA query_only = ON` returning `[SQL: table:pk]`. |
| **System Logs** | `.log`, `.json` (NDJSON), `.csv` in `data/logs/` | **6** files, **48,000** records (`48,002` raw lines incl. CSV headers): `auth_access.log` (5,000), `cloud_acl_audit.json` (8,000), `moderation_audit.log` (5,000), `rtmp_ingest.log` (10,000), `gifting_events.csv` (10,000 rows), `payment_gateway.csv` (10,000 rows) | Stream-scanned line-by-line by `search_logs_data()` keeping 1-based line numbers, domain signal boosts (`PUT_BUCKET_ACL`, `ERR_DROP_CONN`, etc.), and per-signature diversification. |
| **Emails** | `data/emails/emails.json` + `data/emails/attachments/` | **200** emails + **2** `.txt` attachments | Keyword-scored by `search_emails_data()` over headers, bodies, and attachments, followed by `_expand_email_threads()` pulling sibling emails with matching `thread_id`. |
| **Slack** | `data/slack/messages.json`, `channels.json`, `users.json` | **650** messages across **7** channels and **60** users | Joined with user/channel directories in `search_slack_data()`, followed by `_expand_slack_threads()` pulling sibling thread replies matching `(channel_id, thread_ts)`. |

---

## Setup and Installation

### Prerequisites

- Python `3.11` or `3.12` (verified on Python `3.12.16`)
- Docker Desktop or OrbStack (for PostgreSQL + `pgvector`)
- A Google Gemini API key from [Google AI Studio](https://aistudio.google.com/app/apikey)

### 1. Clone, Create Virtual Environment, and Install Dependencies

```bash
git clone <repository-url>
cd business-ai-assistant

python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### 2. Configure Environment Variables

Copy `.env.example` to `.env` and fill in your key (keep secrets out of git):

```bash
cp .env.example .env
```

| Variable | Required | Default | Description |
|---|---|---|---|
| `GOOGLE_API_KEY` | Yes (or `GEMINI_API_KEY`) | — | Primary Google Gemini API key (`GOOGLE_API_KEY` takes precedence over `GEMINI_API_KEY`) |
| `GEMINI_API_KEY` | Fallback if `GOOGLE_API_KEY` unset | — | Alternate Gemini API key environment variable |
| `GEMINI_CHAT_MODEL` | No | `gemini-3.8-flash` | Primary Gemini model for routing, SQL generation, and streamed answers |
| `GEMINI_CHAT_FALLBACK_MODELS` | No | `gemini-3.5-flash,gemini-3.5-flash-lite` | Comma-separated fallback chat models tried automatically on `429`/`503` capacity errors |
| `GEMINI_EMBEDDING_MODEL` | No | `gemini-embedding-001` | Embedding model used during ingestion and pgvector retrieval |
| `EMBEDDING_DIMENSIONS` | No | `768` | Output vector size; must match `public.document_chunks` column dimension |
| `DATABASE_URL` | No | `postgresql+psycopg://bizrag:bizrag_dev_password@localhost:5432/bizrag` | PostgreSQL connection URL (constructed from `POSTGRES_*` vars if omitted) |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_HOST` / `POSTGRES_PORT` / `POSTGRES_DB` | No | `bizrag` / `bizrag_dev_password` / `localhost` / `5432` / `bizrag` | Component parts used when `DATABASE_URL` is omitted |
| `VECTOR_TABLE_NAME` | No | `document_chunks` | PostgreSQL vector table in `public` schema |
| `CHUNK_SIZE` | No | `1000` | Maximum characters per chunk (`> CHUNK_OVERLAP`) |
| `CHUNK_OVERLAP` | No | `150` | Character overlap between adjacent chunks (`>= 0`) |
| `RETRIEVAL_TOP_K` | No | `5` | Base Top-K setting (`_enrich_per_source_coverage` raises document search to `max(12, RETRIEVAL_TOP_K + 7)`) |
| `MAX_UPLOAD_MB` | No | `25` | File size ceiling validated by `validate_file_input` |
| `SQL_SCHEMA_NAME` | No | `biz` | PostgreSQL business schema name for structured ingestion / SQL QA |
| `READONLY_DATABASE_URL` | No | `None` | Optional dedicated read-only PostgreSQL URL (otherwise uses `SET TRANSACTION READ ONLY`) |
| `MAX_SQL_ROWS` | No | `100` | Hard `LIMIT` ceiling on SQL query execution (`execute_read_only_sql` / `execute_sqlite_readonly`) |
| `SQL_TIMEOUT_MS` | No | `5000` | SQL execution timeout in milliseconds |
| `MAX_AGENT_STEPS` | No | `8` | Step configuration read by `Settings` |
| `DEBUG_RETRIEVAL` | No | unset (`"1"` enables) | When `"1"`, logs retrieved chunks (`source_type`, `id`, `score`, snippet) and prompt length to logger `mwi.retrieval_debug` |

### 3. Start Database, Index Documents, and Run

```bash
# 1. Start PostgreSQL + pgvector container
docker compose up -d db

# 2. Verify PostgreSQL, pgvector, and SQLite health
.venv/bin/python main.py health

# 3. Index the 30 enterprise documents (idempotent; skips unchanged SHA-256 docs)
.venv/bin/python main.py index-docs

# 4. Launch the Streamlit chat app
.venv/bin/streamlit run app.py
```

Open **http://localhost:8501** in your browser.

---

## Usage

On initial load (empty chat), click any starter prompt chip or type a question in the bottom chat bar (`Ask MWI Intelligence a question...`). Ask follow-up questions in the same chat session — the last 8 messages are passed as conversation context to resolve references such as `"those"` or `"that creator"`. Use **New chat** in the sidebar to start a fresh thread (saved in **Recent chats** for the current browser session).

### Starter Example Questions

1. **Q1 (Onboarding Exception Payout):**
   > Which creator received a major Q3 payout despite failing mandatory onboarding requirements? How much was paid, and who approved it?
2. **Q2 (Cloud Exposure):**
   > Which cloud storage bucket caused the PII and SDK exposure? What files were inside it, and which security standard did it violate?
3. **Q3 (DMCA / RTMP):**
   > Did creator suspensions or DMCA copyright strikes disrupt RTMP streaming reliability or payouts?

### Example Output Format (Q1)

```text
Answer:
• Creator: AetherStream (CR-208), who failed mandatory onboarding because their KYC status remained PENDING due to a PAN-to-bank OCR formatting mismatch, despite exceeding the 10,000 watch-hour minimum with 48,200 Q3 watch hours.
• Amount Paid: ₹4,20,000 net (₹6,00,000 gross minus a ₹1,80,000 platform fee at the 30% Partner cut) via payout PAY-8801 on October 5, 2026.
• Approved By: Finance Operations Lead Priya Sharma (EMP-040), following an exception request from Account Manager Arjun Sen ahead of the Diwali campaign rollout.

Supporting Evidence:
• Policy & Financial Docs: MWI_Creator_Monetization_Policy_v4.pdf (#p2–#p3) mandates kyc_status = 'VERIFIED' and ≥ 10,000 watch hours; Q3_2026_Financial_Summary.pdf (#p2) records CR-208 as pending KYC OCR.
• SQLite Database: creators:CR-208 and payouts:PAY-8801 confirm kyc_status='PENDING', watch_hours_q3=48200, payout_status='PAID', gross_inr=600000.0, platform_fee_inr=180000.0, net_inr=420000.0, approved_by='EMP-040', and paid_at='2026-10-05T10:00:00Z'.
• Emails: EM-0013 (2026-10-05T09:15:00Z, arjun.sen@mwi.in) requests the exception payout; EM-0014 (2026-10-05T10:05:00Z, priya.sharma@mwi.in) confirms releasing PAY-8801 despite the PENDING KYC status.
• Slack Logs: SL-0158–SL-0159 (2026-09-19, #creator-partnerships) flag the blurry PAN keeping CR-208 in PENDING, and SL-0196–SL-0198 (2026-10-05) confirm EMP-040 pushed PAY-8801 through in a rush batch.
```

---

## Response Screenshots

Full gallery: **[`response/README.md`](response/README.md)** (converted from [`RagQuest - Response`](response/RagQuest%20-%20Response/RagQuest%20-%20Response%2042cd2307b8bc80c1a54ff5310e8fb438.html) so screenshots render directly on GitHub).

<details open>
<summary><strong>Q1 — Mumbai Live-Stream Server (ingest-bom-03) Broadcast Drops</strong></summary>

<p><em>What caused Mumbai live-stream server ingest-bom-03 to drop active broadcasts on November 14, 2026?</em></p>

<img src="response/RagQuest%20-%20Response/Screenshot_2026-12-04_at_11.15.36_AM.png" alt="Q1 Response - Part 1" width="100%" />
<img src="response/RagQuest%20-%20Response/Screenshot_2026-12-04_at_11.16.19_AM.png" alt="Q1 Response - Part 2" width="100%" />
<img src="response/RagQuest%20-%20Response/Screenshot_2026-12-04_at_11.16.31_AM.png" alt="Q1 Response - Part 3" width="100%" />

</details>

<details>
<summary><strong>Q2 — VortexPlays (CR-512) Suspension &amp; DMCA Copyright Claim</strong></summary>

<p><em>Why was CR-512 (VortexPlays) suspended on October 22, 2026, who sent the final copyright claim, and how was the rule applied?</em></p>

<img src="response/RagQuest%20-%20Response/Screenshot_2026-12-04_at_11.17.03_AM.png" alt="Q2 Response - Part 1" width="100%" />
<img src="response/RagQuest%20-%20Response/image.png" alt="Q2 Response - Part 2" width="100%" />
<img src="response/RagQuest%20-%20Response/Screenshot_2026-12-04_at_11.17.41_AM.png" alt="Q2 Response - Part 3" width="100%" />

</details>

<details>
<summary><strong>Q3 — Unauthorized Custom Ad-Revenue Split (CR-409)</strong></summary>

<p><em>Which Partner creator received an unauthorized custom ad-revenue split above 70/30, who granted it, and which rule was broken?</em></p>

<img src="response/RagQuest%20-%20Response/Screenshot_2026-12-04_at_11.18.12_AM.png" alt="Q3 Response - Part 1" width="100%" />
<img src="response/RagQuest%20-%20Response/Screenshot_2026-12-04_at_11.19.33_AM.png" alt="Q3 Response - Part 2" width="100%" />

</details>

<details>
<summary><strong>Q4 — Coordinated Super-Crown Gifting Bursts (AG-09)</strong></summary>

<p><em>Which creators received suspicious coordinated Super-Crown gifting bursts in November, from which accounts and IP block, and what share of their revenue did it make up?</em></p>

<img src="response/RagQuest%20-%20Response/Screenshot_2026-12-04_at_11.19.53_AM.png" alt="Q4 Response - Part 1" width="100%" />
<img src="response/RagQuest%20-%20Response/Screenshot_2026-12-04_at_11.20.07_AM.png" alt="Q4 Response - Part 2" width="100%" />

</details>

<details>
<summary><strong>Q5 — PixelQueen (CR-715) Moderation Attenuation &amp; Cover-Up Attempt</strong></summary>

<p><em>How did Devika Nair (EMP-054) react when PixelQueen threatened to go public, and how was the attempted cover-up caught?</em></p>

<img src="response/RagQuest%20-%20Response/Screenshot_2026-12-04_at_11.21.31_AM.png" alt="Q5 Response - Part 1" width="100%" />
<img src="response/RagQuest%20-%20Response/Screenshot_2026-12-04_at_11.21.42_AM.png" alt="Q5 Response - Part 2" width="100%" />

</details>

---

## Answer Format Specification

Enforced by `ANSWER_PROMPT_TEMPLATE` in [src/chat_assistant.py](file:///Users/ananadmauya/Desktop/business-ai-assistant/src/chat_assistant.py):

- **Structure**: Always opens directly with `Answer:` (2–4 labeled bullets, one per sub-question) followed by `Supporting Evidence:` (one bullet per retrieved source type in order: `Policy & Financial Docs`, `SQLite Database`, `Emails`, `Slack Logs`, `Cloud Audit Log / System Logs`).
- **Citation Syntax**:
  - Documents: `filename (#p2)` or `#p1–#p3`
  - SQLite rows: `table:ID` with exact column values used (e.g., `creators:CR-208`, `payouts:PAY-8801`)
  - Emails: `EM-xxxx` with UTC time and sender
  - Slack: `SL-xxxx` (or range `SL-0158–SL-0159`) with `#channel` and date
  - Logs: `filename` + line number(s) (e.g., `cloud_acl_audit.json (line 7108, lines 7219–7268)`)
- **Formatting & Grounding Rules**:
  - Use `₹` with Indian digit grouping (`₹4,20,000`) and ISO UTC timestamps (`2026-10-05T10:00:00Z`).
  - Keep total answer concise (~250 words), 1–3 sentences per bullet, plain characters (`≥`, `₹`, `–`), no tables or LaTeX.
  - Never invent IDs, amounts, or line numbers; write `UNAVAILABLE` plus a brief missing-data clause when evidence is absent.
  - Report conflicting evidence across sources inline rather than picking one silently.
  - Separate confirmed facts from inference explicitly (e.g., `'No evidence links X to Y; the logs attribute Z to W'`).
- **Epistemic Taxonomy (CLI Investigation Pipeline)**: The underlying investigation schemas (`src/investigation_schemas.py`, `src/investigation_graph.py`) additionally classify findings across `CONFIRMED_FACT`, `SUPPORTED_HYPOTHESIS`, `ANOMALY_DETECTED`, `POLICY_ONLY`, `INCONCLUSIVE`, `NOT_SUPPORTED`, and `NON_COMPARABLE_SCOPE`.

---

## Configuration

| Parameter | Default | Where Set | Notes |
|---|---|---|---|
| `RETRIEVAL_TOP_K` | `5` | `.env` / `src/config.py` | Base vector search `k`; `_enrich_per_source_coverage` uses `max(12, retrieval_top_k + 7)` |
| Per-source chunk caps | `document: 10`, `sql: 5`, `email: 10`, `slack: 14`, `log: 8` | `_enrich_per_source_coverage()` in `src/chat_assistant.py` | Balances evidence across all 5 sources before prompt construction |
| Answer `temperature` | `0.1` | `app.py` / `stream_formatted_answer()` | Low temperature for factual synthesis (`0.0–0.2` target; ignored by models with fixed sampling defaults) |
| Follow-up `temperature` | `0.3` | `app.py` / `generate_followup_suggestions()` | Slightly higher variety for 3 concise follow-up questions |
| History window | `8` messages | `app.py` (`[-8:]`) / `format_conversation_history()` | Formats last 8 user/assistant messages (each truncated at `500` chars) for reference resolution |
| `inv_rate_sleep` | `True` | Sidebar **Settings** (`app.py`, `frontend/state.py`) | Sleeps `1.5s` between `429` model fallbacks during streaming |
| `inv_max_iter` | `5` | Sidebar **Settings** (`app.py`, `frontend/state.py`) | Legacy state parameter (`1–6`); does **not** loop single-turn chat retrieval in `app.py` (`run_orchestrator` executes once per turn) |
| `debug_retrieval` | `False` (or `True` if `DEBUG_RETRIEVAL=1`) | Sidebar **Settings** / env var | Prints & logs chunk `(source_type, id, score, snippet)` and `final_prompt_len` |
| `CHUNK_SIZE` / `CHUNK_OVERLAP` | `1000` / `150` | `.env` / `src/config.py` | Applied by `RecursiveCharacterTextSplitter` during `main.py index-docs` |
| `MAX_SQL_ROWS` / `SQL_TIMEOUT_MS` | `100` / `5000` | `.env` / `src/config.py` | SQL row limit and timeout; prompt evidence formats up to `15` prioritized SQL rows |

---

## Testing and Evaluation

### 1. Automated Test Suite (Offline)

Runs all **139 tests** across 26 modules without needing PostgreSQL or live Gemini calls:

```bash
.venv/bin/python -m compileall -q app.py main.py src frontend tests
.venv/bin/pytest -v
```

Key UI & chat verification lives in [tests/test_ui_redesign.py](file:///Users/ananadmauya/Desktop/business-ai-assistant/tests/test_ui_redesign.py), covering prompt building, `split_answer_and_evidence()`, `format_answer_markdown()` on Q1 & Q2 reference answers, range-expanding `resolve_citations_in_text()`, `_expand_email_threads()`, `_expand_slack_threads()`, `format_retrieval_debug_report()`, follow-up generation, `feedback.jsonl` logging, and Streamlit `AppTest` chat flows.

### 2. CLI Smoke & Live 20+ Case Evaluation

With Docker PostgreSQL running and valid `GOOGLE_API_KEY`:

```bash
.venv/bin/python main.py health
.venv/bin/python main.py smoke        # Milestone 1 Doc RAG smoke
.venv/bin/python main.py smoke-sql    # Milestone 2 SQL QA smoke
.venv/bin/python main.py smoke-m3     # Milestone 3 5-source orchestrator smoke
.venv/bin/python main.py smoke-m5     # Milestone 5 autonomous investigation smoke
.venv/bin/python -m src.evaluation    # Evaluates evals/milestone4_eval_dataset.json -> evals/latest_eval_results.json
```

### 3. Running Q1 and Q2 as Chat Regression Checks

Run via the Streamlit UI starter chips (`example_chip_0` / `example_chip_1`) or programmatically with `ask_intelligence_assistant()` from [src/chat_assistant.py](file:///Users/ananadmauya/Desktop/business-ai-assistant/src/chat_assistant.py):

- **Q1 passing output**: Names `AetherStream (CR-208)`, `kyc_status='PENDING'`, PAN/bank OCR mismatch, `48,200` vs `10,000` watch hours, `₹4,20,000` net (`₹6,00,000` gross, `30%` fee `₹1,80,000`), `PAY-8801`, `Priya Sharma (EMP-040)`, `Arjun Sen` (`EM-0013` / `EM-0014`), and cites `MWI_Creator_Monetization_Policy_v4.pdf`, `Q3_2026_Financial_Summary.pdf#p2`, `creators:CR-208`, `payouts:PAY-8801`, `EM-0013`, `EM-0014`, and `SL-0158–SL-0159` / `SL-0196–SL-0198`.
- **Q2 passing output**: Names `s3://mwi-staging-webrtc-sdk-01`, `public-read` ACL misconfiguration, `webrtc_sdk_v3_internal.tar.gz (48,219,040 bytes)`, `payout_ledger_q3_2026.csv`, `Section 4.2` of `Cloud_Configuration_Standard.pdf (#p2)`, `cloud_acl_audit.json` (`line 7108`, `lines 7219–7268`), `EM-0041`/`EM-0048`, and `SL-0315–SL-0320`.

---

## Known Limitations and Troubleshooting

| Symptom | Likely Cause | Diagnosis / Fix |
|---|---|---|
| **Gemini 429 / 503 error or thin SQL answers** | Upstream API rate limit (`15 RPM` free tier) or capacity spike; if SQL step fails with `503`, `sql_result` is empty for that turn | Keep **Wait & retry on Gemini 429 limits** enabled in Settings; use the inline **Retry** button; fallback chain tries `gemini-3.5-flash` -> `gemini-3.5-flash-lite` |
| **Missing details / thinner answer than expected** | Keyword search on emails/Slack/logs missed non-matching phrasing, or `sql_result` hit `503`/returned `>15` unprioritized rows | Enable **Debug retrieval logging** in sidebar Settings (or `DEBUG_RETRIEVAL=1`) to inspect exact `(source_type, id, score, text)` and `final_prompt_len` in logs and the `"Debug · Retrieval Chunks & Prompt Length"` expander |
| **PostgreSQL / pgvector connection error** | Docker DB stopped or wrong `DATABASE_URL` | Run `docker compose up -d db` and verify `.venv/bin/python main.py health` |
| **`Embedding dimension mismatch`** | `EMBEDDING_DIMENSIONS` changed after creating `public.document_chunks` | Match `.env` (`768`) to the existing table or change `VECTOR_TABLE_NAME` before re-indexing |
| **`no selectable text found` on PDF** | Scanned image-only PDF without embedded text | OCR is **not included** (`src/ingestion.py`); convert to searchable PDF/TXT/MD first |
| **UI card clipping or button wrapping issues** | Fixed `height` / `overflow: hidden` or multi-column long text buttons | CSS sets `height: auto !important; overflow: visible !important` on chat containers (`frontend/styles/theme.py`) and stacks follow-ups on individual lines |
| **Follow-up context limitations** | `build_retrieval_question()` packs the last 8 messages into a single query string for `run_orchestrator()` | Rephrase explicitly if follow-up pronoun resolution drifts |

---

## Roadmap / Planned Improvements

These items are **Planned / Not yet implemented** in the current application:

- **First-class conversation history in `run_orchestrator`**: Pass structured `conversation_history` natively rather than concatenating history into the retrieval query string (`src/chat_assistant.py` `TODO`).
- **Dense embeddings / cross-encoder reranking for comms & logs**: Currently only `data/documents/` uses `pgvector` embeddings; emails, Slack, and logs rely on keyword scoring + thread expansion (`src/comms_logs.py`).
- **OCR support for scanned PDFs**: Currently unimplemented (`src/ingestion.py`).
- **Native multi-turn regression runner for `chat_assistant`**: `src/evaluation.py` evaluates `run_orchestrator()` directly rather than `ask_intelligence_assistant()` / `ANSWER_PROMPT_TEMPLATE`.

---

## Security Notes

- **Never commit `.env` or API keys**: `.gitignore` excludes `.env`, `.streamlit/secrets.toml`, `data/documents/*`, `data/database/`, `data/chat_history.db*`, `data/emails/`, `data/logs/`, `data/slack/`, and `feedback.jsonl`. Use `.env.example` with placeholder values when sharing configuration.
- **Read-only SQL defense in depth**: LLM-generated SQL is parsed via `sqlparse` (`validate_read_only_sql()`), restricted to a single `SELECT` / `WITH ... SELECT` referencing allowlisted tables (blocking DDL/DML, comments, semicolons, `pg_catalog`, `information_schema`, `pg_read_file`, etc.), and executed under PostgreSQL `SET TRANSACTION READ ONLY` + `statement_timeout` or SQLite `uri=True` (`?mode=ro` + `PRAGMA query_only = ON`).
- **Prompt injection defense**: Retrieved chunks are treated strictly as untrusted data and delimited inside prompts (`<evidence_text>` / `[DOC ...]` / `[SQL ...]` blocks) with explicit system rules ignoring directives embedded inside emails, logs, or documents.
- **Confidential dataset handling**: The MWI dataset contains realistic creator earnings, KYC statuses, internal employee IDs, IP addresses, and security audit trails (`mwi_enterprise.db`, `payout_ledger_q3_2026.csv`, `cloud_acl_audit.json`, `emails.json`). Treat both the data files and exported `feedback.jsonl` logs as confidential.
