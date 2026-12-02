# Business Intelligence Assistant — Milestones 1, 2 & 3

Multi-source Business Intelligence Assistant built with Python 3.12, LangChain, Google Gemini (`gemini-3.8-flash` with automatic `gemini-3.5-flash` fallback + `gemini-embedding-001`), PostgreSQL + `pgvector`, and Streamlit:
- **Milestone 1 (Document RAG):** PDF, DOCX, TXT, and Markdown ingestion into `public.document_chunks` with citations.
- **Milestone 2 (Structured Data & SQL):** CSV, Excel (`.xlsx`), and SQLite (`.db`/`.sqlite`) ingestion into schema `biz` with validated read-only NL-to-SQL.
- **Milestone 3 (LangGraph Orchestrator):** Explicit 5-node `StateGraph` (`classify_query` -> `search_documents` / `query_database` -> `aggregate_evidence` -> `generate_final_answer`) with Pydantic schemas, deterministic cross-source analysis, and 6-section grounded reports.

See [docs/PROJECT_LEARNING_GUIDE.md](docs/PROJECT_LEARNING_GUIDE.md) for a complete component-by-component architecture guide.

## 1. Prerequisites

- macOS/Linux terminal (`zsh`)
- Python 3.11 or 3.12 (verified with Python 3.12.16)
- Docker Desktop or OrbStack (for local `pgvector/pgvector:pg16`)
- Google Gemini API key ([Google AI Studio](https://aistudio.google.com/app/apikey))

## 2. Setup virtual environment

```bash
/opt/homebrew/bin/python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

## 3. Configure environment variables

```bash
cp .env.example .env
```

Edit `.env` and set `GOOGLE_API_KEY` (or `GEMINI_API_KEY`). Never commit `.env` or print keys.

## 4. Start PostgreSQL + pgvector

```bash
docker compose up -d db
# If using OrbStack without `docker` in PATH:
# /Applications/OrbStack.app/Contents/MacOS/xbin/docker-compose up -d db
```

The app automatically verifies connectivity and runs `CREATE EXTENSION IF NOT EXISTS vector;` safely on startup.

## 5. Verify health & run tests

```bash
# Syntax check & unit tests (mocked; no API key or running DB required)
python -m compileall -q app.py main.py src tests
pytest -v

# Database & pgvector health check
python main.py health

# Index all documents in data/documents (idempotent)
python main.py index-docs

# Optional live smoke tests (Milestone 1, 2, and 3)
python main.py smoke
python main.py smoke-sql
python main.py smoke-m3
```

## 6. Run the Streamlit app

```bash
streamlit run app.py
```

1. Upload `.pdf`, `.docx`, `.txt`, or `.md` files and click **Save and index uploaded files**, or place files in `data/documents/` and click **Index files already in data/documents**.
2. Re-indexing unchanged files is idempotent (skipped without duplicates); modified files with the same filename replace only their own chunks.
3. Ask a question in the chat box and inspect **Evidence retrieved** for `[S1]`/`[S2]` source names, 1-based PDF pages, chunk indices, cosine distances, and excerpts.

## Notes & Milestone Boundaries

- CSV/Excel files and SQL querying are reserved for Milestone 2.
- Scanned/image-only PDFs produce a warning; OCR is not included in Milestone 1.
- Keep `GEMINI_EMBEDDING_MODEL` and `EMBEDDING_DIMENSIONS` consistent with `VECTOR_TABLE_NAME`. If you change dimensions, use a new `VECTOR_TABLE_NAME` or recreate the table before re-indexing.
