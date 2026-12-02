# Multi-Source Business Intelligence Assistant (MWI RAG-Quest 2026)

A production-oriented, five-source Business Intelligence Assistant built with **Python 3.12**, **LangGraph**, **LangChain**, **Google Gemini**, **PostgreSQL + `pgvector`**, **SQLite (`?mode=ro`)**, and **Streamlit**.

Across Milestones 1–5, the system unifies unstructured policy/postmortem documents, relational SQL databases, operational system logs, corporate emails, and Slack workspace archives into grounded answers and audited 13-section investigation reports preserving exact organizer citations.

---

## 1. Core Capabilities (Milestones 1–5)

- **Milestone 1 — Document RAG (`src/ingestion.py`, `src/retrieval.py`, `src/rag.py`, `src/vector_store.py`):**
  - Parses PDF (`PyMuPDF` with 1-based page numbers), DOCX (`python-docx`), TXT, and Markdown.
  - Uses SHA-256 `document_id` + deterministic UUIDv5 chunk IDs for idempotent indexing into PostgreSQL `public.document_chunks` (`pgvector`, `gemini-embedding-001` at `768` L2-normalized dimensions).
- **Milestone 2 — Read-Only SQL Assistant (`src/structured_ingestion.py`, `src/sql_executor.py`, `src/sqlite_executor.py`, `src/sql_qa.py`):**
  - Strictly validates read-only `SELECT` / `WITH ... SELECT` queries via `sqlparse` + AST keyword/identifier/schema/table allowlisting before execution (`SET TRANSACTION READ ONLY` + statement timeout on PostgreSQL `biz`, or SQLite `?mode=ro` + `PRAGMA query_only = ON` on `data/database/mwi_enterprise.db`).
  - Caps output rows at `MAX_SQL_ROWS` (`100`) and emits `[SQL: table:pk]` citations.
- **Milestone 3 — LangGraph Five-Source Orchestrator (`src/orchestrator.py`, `src/tools.py`, `src/comms_logs.py`):**
  - Routes queries across **Auto** or **Manual** five-source selection (`documents`, `sql`, `logs`, `emails`, `slack`), builds chronological UTC timelines, and synthesizes cited responses.
- **Milestone 4 — Evidence Analysis & Evaluation Framework (`src/evidence_analysis.py`, `src/evaluation.py`):**
  - Performs scope-guarded numeric comparison (skipping years, error/TDS codes, and mismatched currencies/periods/units via `NON_COMPARABLE_SCOPE`), detects hallucinated citations, and scores live accuracy/recall/latency over [milestone4_eval_dataset.json](evals/milestone4_eval_dataset.json).
- **Milestone 5 — Iterative Autonomous Business Investigation Workspace (`src/investigation_graph.py`, `src/data_discovery.py`, `src/analytics.py`, `src/security_analysis.py`, `src/financial_reconciliation.py`, `src/infrastructure_analysis.py`, `src/fraud_investigation.py`, `src/dmca_enforcement_analysis.py`):**
  - Executes `understand_problem -> discover_data -> plan_investigation -> execute_investigation_step -> analyze_and_verify -> generate_report` with unique `INV-*` state isolation, dynamic table relationship inference, transparent per-source execution tracking, 6-category finding classification counts (`CONFIRMED_FACT`, `SUPPORTED_HYPOTHESIS`, `ANOMALY_DETECTED`, `POLICY_ONLY`, `INCONCLUSIVE`, `NOT_SUPPORTED`), reconciled evidence counts, and 13-section executive reports.

---

## 2. Architecture Diagram

```mermaid
flowchart LR
    UI["Streamlit 4-Tab UI (app.py) / CLI (main.py)"] --> M1["Tab 1: Document RAG (src/rag.py)"]
    UI --> M2["Tab 2: Structured SQL Assistant (src/sql_qa.py)"]
    UI --> M3["Tab 3: 5-Source LangGraph Q&A (src/orchestrator.py)"]
    UI --> M5["Tab 4: Investigation Workspace (src/investigation_graph.py)"]

    M1 --> PG[("PostgreSQL + pgvector\npublic.document_chunks (768d)")]
    M2 --> BIZ[("PostgreSQL schema: biz\n& SQLite mwi_enterprise.db (?mode=ro)")]

    M3 & M5 --> TOOLS["Five-Source Tool Layer (src/tools.py)"]
    TOOLS --> T1["search_documents -> [DOC: file#pN]"]
    TOOLS --> T2["query_business_database -> [SQL: table:pk]"]
    TOOLS --> T3["search_logs_tool -> [LOG: file:line]"]
    TOOLS --> T4["search_emails_tool -> [EMAIL: email_id]"]
    TOOLS --> T5["search_slack_tool -> [SLACK: msg_id]"]

    T3 & T4 & T5 --> FILES[("data/logs, emails, slack")]
    M5 --> ANALYZERS["Deterministic Domain & Evidence Analyzers\n(security, financial, infra, fraud, dmca, analytics)"]
    M1 & M2 & M3 & M5 --> LLM["Google Gemini Fallback Chain\ngemini-3.8-flash -> 3.5-flash -> 3.5-flash-lite -> Deterministic Fallback"]
```

---

## 3. Investigation Data Flow Diagram

```mermaid
flowchart TD
    Q["User Business Problem\n(+ Unique INV-* ID & Clean State)"] --> UP["1. understand_problem\nProblemUnderstanding"]
    UP --> DD["2. discover_data\nDynamic PGvector + SQLite (11 tables) + Logs/Emails/Slack Scan"]
    DD --> PL["3. plan_investigation\nStructured Steps + Initial Hypotheses H1..Hk"]
    PL --> EX["4. execute_investigation_step (bounded by max_iterations)\nLead Extraction + Domain-Scoped Retrieval + Read-Only SQL"]
    EX --> AV["5. analyze_and_verify\nContamination Filter + Deduplication + UTC Timeline +\nDeterministic Metrics + Source Execution + Completion Status"]
    AV -- "pending_steps & iteration < max_iterations" --> EX
    AV -- "budget reached or steps complete" --> GR["6. generate_report\nGrounded 13-Section Report (LLM or Deterministic Fallback)"]
```

---

## 4. Technology Stack & Design Choices

| Technology | Role in Architecture | Why Chosen |
|---|---|---|
| **Python 3.12 + Pydantic v2** | Strongly typed state, tool I/O, and report verification schemas | Prevents silent schema drift across LangGraph nodes and structured Gemini outputs |
| **LangGraph (`StateGraph`)** | Stateful multi-step orchestration & iterative investigation loop | Explicit inspectable state transitions, bounded iterations, clean session isolation (`INV-*`) |
| **Google Gemini (`langchain-google-genai`)** | Reasoning, structured planning, NL-to-SQL, synthesis + `gemini-embedding-001` | Supports 768d Matryoshka retrieval embeddings and multi-model capacity failover |
| **PostgreSQL 16 + `pgvector`** | Vector index (`public.document_chunks`) + tabular store (`biz.*`) | Single local Docker service (`docker compose`) with ACID integrity and read-only SQL roles |
| **SQLite (`?mode=ro` + `PRAGMA query_only`)** | Direct organizer DB querying (`data/database/mwi_enterprise.db`) | Zero ETL loss, exact primary-key `[SQL: table:pk]` traceability across `11` tables |
| **Streamlit (`app.py`)** | 4-tab interactive workspace + source transparency & evidence inspection | Fast executive inspection without custom frontend boilerplate |
| **`PyMuPDF`, `python-docx`, `openpyxl`, `sqlparse`** | Deterministic document/table extraction and AST-level SQL validation | Preserves 1-based PDF pages cleanly and blocks unsafe SQL before DB execution |

---

## 5. Installation & Setup

### Prerequisites
- macOS or Linux (`zsh`/`bash`)
- Python 3.11 or 3.12 (verified with Python `3.12.16`)
- Docker Desktop or OrbStack (for local `pgvector/pgvector:pg16`)
- Google Gemini API key ([Google AI Studio](https://aistudio.google.com/app/apikey))

### Setup Steps
```bash
# 1. Create and activate virtual environment
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt

# 2. Configure environment variables (never commit .env or expose keys)
cp .env.example .env
# Edit .env to set GOOGLE_API_KEY (or GEMINI_API_KEY)

# 3. Start PostgreSQL + pgvector
docker compose up -d db
# OrbStack CLI alternative:
# /Applications/OrbStack.app/Contents/MacOS/xbin/docker-compose up -d db
```

---

## 6. Startup & Verification Commands

```bash
# 1. Offline syntax check & full unit/regression test suite (129 tests)
.venv/bin/python -m compileall -q app.py main.py src tests
.venv/bin/pytest -v

# 2. Live PostgreSQL + pgvector + SQLite health check
.venv/bin/python main.py health

# 3. Idempotent document indexing (data/documents -> 30 docs / 278 chunks)
.venv/bin/python main.py index-docs

# 4. Launch Streamlit 4-tab web workspace
.venv/bin/streamlit run app.py

# 5. Optional CLI smoke & benchmark commands
.venv/bin/python main.py smoke
.venv/bin/python main.py smoke-sql
.venv/bin/python main.py smoke-m3
.venv/bin/python -m src.evaluation
```

---

## 7. Troubleshooting Guide

| Symptom / Error | Likely Cause | Fix |
|---|---|---|
| `Could not connect to PostgreSQL at ...:5432` | Docker container not running | Run `docker compose up -d db` and verify `.venv/bin/python main.py health` |
| `Embedding dimension mismatch: expected 768, got ...` | `EMBEDDING_DIMENSIONS` mismatch against existing `public.document_chunks` | Match `EMBEDDING_DIMENSIONS=768` or switch `VECTOR_TABLE_NAME` before re-indexing |
| `Report generation fallback used (429 / 503)` | Gemini API transient capacity or free-tier `15 RPM` quota | Built-in failover tries `3.8-flash -> 3.5-flash -> 3.5-flash-lite` then generates a complete deterministic report automatically; retry cleanly after quota resets |
| `no selectable text found` on PDF upload | Scanned image-only PDF | Milestone 1 does not bundle OCR; convert to searchable PDF/TXT/MD or supply OCR output |
| `Forbidden SQL keyword` / `Table ... not in allowlisted business tables` | Unsafe SQL or hallucinated schema name | Inspect schema via sidebar or allowlist; read-only guard intentionally blocks DDL/DML and `sqlite_master` / `pg_catalog` |
| Missing `streamlit` or `docker` binary in shell | Virtualenv not activated or OrbStack CLI path unlinked | Invoke `.venv/bin/streamlit run app.py` and `/Applications/OrbStack.app/Contents/MacOS/xbin/docker` directly |

---

## 8. Five-Minute Competition Demo Script

1. **Minute 0:00–0:45 — Problem & Architecture Overview:** Run `.venv/bin/python main.py health` (or open sidebar health indicators) showing live `pgvector=True` (`30` docs, `278` chunks), `13` PostgreSQL `biz` tables, `11` SQLite tables (`3,299` rows), `6` log files, `200` emails + `2` attachments, and `650` Slack messages (`7` channels). Briefly walk through the LangGraph 5-source state diagram.
2. **Minute 0:45–1:45 — Milestone 1 & 2 Trustworthy Foundations:**
   - In **Tab 1 (Document RAG)**, query `"What are the DMCA intake triage and content disablement SLAs under SOP-LGL-012?"` → show `[S1]` inline citations with exact PDF page numbers (`[DOC: Copyright_and_DMCA_Compliance_SOP.pdf#p1]`) and `<evidence_text>` prompt-injection boundary.
   - In **Tab 2 (SQL Assistant)**, demonstrate a valid read-only SQL query and note `sqlparse` + `PRAGMA query_only = ON` blocking `DELETE`/`DROP`/system catalogs.
3. **Minute 1:45–3:45 — Live Unseen Investigation (Tab 4 — Investigation Workspace):**
   - Select **All 5 sources** and submit Scenario 5:
     `"Investigate whether creator suspensions and copyright enforcement actions affected streaming reliability, monetization and payouts."`
   - Walk through the UI accordions live:
     - **Status Banner & Source Execution Transparency:** Show exact `Available vs Selected vs Executed vs Results` per tool (`documents`, `sql`, `logs`, `emails`, `slack`), reconciled evidence counts (`raw_source_results` vs normalized `tool + analyzer -> unique`), and **Total findings** broken down across the 6 epistemic categories (`CONFIRMED_FACT`, `SUPPORTED_HYPOTHESIS`, `POLICY_ONLY`, `INCONCLUSIVE`).
     - **9-Question Checklist & Hypotheses:** Contrast `CR-512` (`STR-022` SLA: `115m <= 120m` intake, `110m <= 240m` validation-to-disablement, `225m` total; `0` RTMP broadcasts Oct 22–29) with `CR-715` (unauthorized throttling with `0` strikes + denied `DELETE FROM moderation_history`).
     - **Limitation Honesty:** Point out pre-Oct-1 transactions gap, missing inbound notice timestamps for 24/25 strikes, and zero Scenario 4 (`AG-09` / `CR-409` / `OVR-104`) bleed.
4. **Minute 3:45–4:30 — Multi-Scenario Verification & Fault Tolerance:** Highlight cross-scenario isolation, numeric scope guards (`NON_COMPARABLE_SCOPE`), and live `.venv/bin/pytest -v` (`129 passed, 0 failed`) plus `429`/`503` deterministic fallback resilience.
5. **Minute 4:30–5:00 — Competition Q&A Wrap-Up:** Open [FINAL_COMPETITION_READINESS_REPORT.md](docs/FINAL_COMPETITION_READINESS_REPORT.md) and invite judge questions.

---

## 9. Technical Interview Preparation Q&A

1. **How do you prevent cross-investigation contamination between consecutive runs?**
   Every `run_business_investigation()` call creates a fresh `INV-<uuid>` `InvestigationState` with empty `evidence_records`, `verified_findings`, `tool_history`, and analyzer summaries; domain filters (`filter_irrelevant_dmca_evidence`, `filter_irrelevant_fraud_evidence`, `filter_unrelated_security_evidence`) and `_verify_findings` guards exclude out-of-scope records from entering findings or reports.
2. **Why do you run deterministic analyzers alongside Gemini instead of letting the LLM aggregate rows in prose?**
   LLMs miscount large tables, hallucinate percentages, and drift on timestamps. Deterministic Python analyzers compute exact SQL joins (`mwi_enterprise.db`), SLA minute deltas (`115` / `110` / `225`), payment gateway settlement breakdowns, and `10%`/`30%`/`40%` platform fee variances, while Gemini focuses on planning and executive synthesis constrained strictly to the verified JSON payload.
3. **How do you stop prompt injection inside retrieved emails, logs, or PDFs?**
   `SYSTEM_PROMPT` and report prompts treat all retrieved text as untrusted data wrapped in `<evidence_text>` blocks, while NL-to-SQL plans must pass strict single-statement AST validation (`validate_read_only_sql`) against allowlisted tables and read-only DB transactions before execution.
4. **Why separate PostgreSQL `pgvector` and SQLite `?mode=ro`?**
   `pgvector` (`public.document_chunks`) handles dense semantic chunk search (`768d` cosine distance) alongside optional CSV/XLSX ingestion (`biz.*`), whereas `sqlite_executor.py` reads the organizer's `mwi_enterprise.db` directly in read-only URI mode so zero schema fidelity or primary keys are lost in translation.
5. **What happens if Gemini returns `429 RESOURCE_EXHAUSTED` or `503 UNAVAILABLE` mid-demo?**
   `invoke_with_fallback` and `_invoke_structured_with_fallback` automatically cascade through `gemini-3.8-flash -> gemini-3.5-flash -> gemini-3.5-flash-lite` (with bounded rate-limit retry sleeps), and cleanly degrade to `_fallback_understanding`, `_fallback_plan` (`planner_mode="deterministic_fallback"`), and `_deterministic_investigation_report` so the demo always completes with verified citations and quantitative metrics.
6. **How do you prevent false numeric contradictions (like comparing `₹11.3M` to `PG_ERR_4092` or section `194J`)?**
   `src/evidence_analysis.py` filters out years (`1900–2100`), error codes, tax sections (`194J`/`194O`), ratios (`70/30`), CIDR masks (`/24`), and requires compatible metric concepts, currencies, time periods, and gross/net scopes before flagging a discrepancy—emitting `NON_COMPARABLE_SCOPE` otherwise.
7. **How does the system handle genuinely unseen questions outside Scenarios 1–5?**
   Scenario analyzers activate only on explicit domain triggers (with tightened mutual-exclusion regexes validated in `test_competition_readiness_regression.py`). Arbitrary questions route cleanly through `ProblemUnderstanding`, dynamic `discover_available_data` (`infer_table_relationships`, PGvector stats, 5-source inventory), general multi-source search, and generic finding synthesis.

For complete audit metrics and judge readiness verdicts, see [docs/FINAL_COMPETITION_READINESS_REPORT.md](docs/FINAL_COMPETITION_READINESS_REPORT.md) and [docs/PROJECT_LEARNING_GUIDE.md](docs/PROJECT_LEARNING_GUIDE.md).
