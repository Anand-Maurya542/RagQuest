# Milestone 4 — Technical Audit & Quantitative Evaluation Report

**Audit Date:** 2026-12-02  
**Scope:** End-to-end technical audit of **Milestone 1 (Document RAG)**, **Milestone 2 (Read-Only SQL Assistant)**, and **Milestone 3 (LangGraph Multi-Source Orchestrator)** without altering the working UI.  
**Data & Environment:** 30 indexed documents (`278` chunks in PostgreSQL `public.document_chunks` using `gemini-embedding-001` at `768` dimensions), 13 PostgreSQL tables in schema `biz` (`mwi_enterprise.db` + `gifting_events.csv` + `payment_gateway.csv`), primary chat model `gemini-3.8-flash` with fallback chain `gemini-3.5-flash, gemini-3.5-flash-lite`.

---

## 1. Executive Audit Summary

| Audit Dimension | Verdict | Key Measured Evidence |
|---|---|---|
| **1. Document Citation Source & Page Fidelity** | **PASS (with Top-K note)** | **100.0%** source recall (`1.0`), **100.0%** expected PDF page hit rate (`1.0`), and **0/20** page mismatches against raw `pymupdf` pages. Two multi-part doc queries (`Q03`, `Q04`) missed facts located on non-retrieved pages due to `RETRIEVAL_TOP_K=5`. |
| **2. SQL Result Accuracy & Traceability** | **PASS (rate-limit & join caveats)** | **100.0%** accuracy on executed single-table/lookup SQL (`Q07`, `Q09`–`Q12`, `Q17`); **3/3** unsafe/cross-schema SQL attempts blocked live; **14/14** static validator tests pass. `Q13` omitted a `creators` join (`sql_table_recall=0.5`), and 5 cases hit Gemini Free Tier `15 RPM` (`429`) before SQL generation. |
| **3. LangGraph Router & Tool Selection** | **PASS (90.91% live; 100% when LLM available)** | **20/22 (90.91%)** exact route and tool-sequence match across all 22 live cases; **20/20 (100.0%)** when `classify_query` did not hit `429`. Both mismatches (`Q08`, `Q09`) came from safe fallback to `"both"` under `429`. |
| **4. Cross-Source Evidence Support** | **PASS** | `Q17` (`INC-2026-008` + `EMP-015`) and `Q13` (`PAY-8801` + `POL-MON-004`) linked exact SQL rows and document citations; **0** fabricated `[DOC-k]`/`[SQL-k]` citations (`citation_accuracy = 1.0`). |
| **5. Unsupported Conclusions & Hallucination Control** | **PASS** | **3/3 (100.0%)** abstention rate on unanswerable/missing-evidence queries (`Q20`–`Q22`); explicit abstention on partial/failed tool runs (`Q03`, `Q04`, `Q08`, `Q14`–`Q16`). |
| **6. Conflicting Source Detection** | **PARTIAL PASS** | Deterministic numeric discrepancy detection (`analyze_evidence()`) verified in automated unit tests (`-80,000` / `-16.0%` conflict flagged); qualitative policy-vs-status conflicts currently rely on LLM synthesis rather than deterministic rule checks. |
| **7. Error & Missing-Data Handling** | **PASS (with RPM bottleneck)** | **73/73** unit/audit tests pass (all 10 orchestrator failure scenarios included); zero unhandled crashes during live `429`/`503`/`504` spikes, with deterministic 6-section fallback reports generated cleanly (`Q08`, `Q14`). |

---

## 2. Quantitative Benchmark Metrics (22-Question Evaluation Dataset)

Dataset: [evals/milestone4_eval_dataset.json](file:///Users/ananadmauya/Desktop/business-ai-assistant/evals/milestone4_eval_dataset.json)  
Evaluation runner: [src/evaluation.py](file:///Users/ananadmauya/Desktop/business-ai-assistant/src/evaluation.py) (`python -m src.evaluation`)  
Raw recorded output: [evals/latest_eval_results.json](file:///Users/ananadmauya/Desktop/business-ai-assistant/evals/latest_eval_results.json)

| Metric | Observed Value | Denominator / Notes |
|---|---:|---|
| **Total Live Cases Executed** | **22** | 6 `documents`, 6 `sql`, 5 `both`, 2 `direct`, 3 `missing_evidence` |
| **Route Selection Accuracy** | **90.91%** (`0.9091`) | `20/22` (`100%` on the 20 non-429 classifications) |
| **Tool Selection Accuracy** | **90.91%** (`0.9091`) | `20/22` exact ordered tool list match |
| **Citation Validity Accuracy** | **100.00%** (`1.0000`) | `22/22` (`0` fabricated `[DOC-k]` or `[SQL-k]` IDs) |
| **Document Source Recall** | **100.00%** (`1.0000`) | Measured across all 11 cases with `expected_doc_sources` |
| **Document 1-Based Page Hit Rate** | **100.00%** (`1.0000`) | Measured across all 10 PDF cases with `expected_doc_pages` |
| **SQL Table Recall** | **54.17%** (`0.5417`) | Lowered by 5 live `429` SQL-gen failures (`Q08`, `Q14`, `Q15`, `Q16`), 1 `cannot_answer` (`Q21`), and 1 missing join (`Q13`); **100%** on non-429 answerable SQL (`Q07`, `Q09`–`Q12`, `Q17`) |
| **Mean Expected Fact Recall** | **79.41%** (`0.7941`) | Across 17 factual cases (impacted by `Q08`/`Q14` `429` failures and `Q03`/`Q04` multi-page Top-K misses) |
| **Abstention Accuracy (Missing Evidence)** | **100.00%** (`1.0000`) | `3/3` (`Q20`, `Q21`, `Q22`) correctly refused to hallucinate |
| **Latency — Min / Median (p50) / Mean** | **4.30s / 7.58s / 9.51s** | `4,301.1 ms` / `7,577.8 ms` / `9,513.5 ms` |
| **Latency — p95 / Max** | **16.34s / 34.92s** | `16,343.6 ms` / `34,919.4 ms` (`Q02` failover spike) |

---

## 3. Detailed Per-Question Results (Live Run)

| ID | Category | Exp -> Act Route | Tools Match | Cite Valid | Doc Src / Page | SQL Table Recall | Fact Recall / Abstention | Latency (ms) | Errors / Audit Notes |
|---|---|---|---|---|---|---:|---|---:|---|
| **Q01** | `documents` | `documents` -> `documents` | Yes | Yes | 1.0 / True | — | `1.00` | 16,343.6 | Retrieved `MWI_Creator_Monetization_Policy_v4.pdf` p1–p3 |
| **Q02** | `documents` | `documents` -> `documents` | Yes | Yes | 1.0 / True | — | `1.00` | 34,919.4 | Retrieved `Q3_2026_Financial_Summary.pdf` p2 (`31`, `786,797`, `68.99%`) |
| **Q03** | `documents` | `documents` -> `documents` | Yes | Yes | 1.0 / True | — | `0.33` | 6,960.9 | Retrieved p1–p2 (`2-hour`), missed p3 (`EMP-002`, `EMP-050`) in Top-5 |
| **Q04** | `documents` | `documents` -> `documents` | Yes | Yes | 1.0 / True | — | `0.50` | 6,859.2 | Retrieved p1 & p3 (`10.42.0.0/16`), missed p2 (`cloud_acl_audit.json`) |
| **Q05** | `documents` | `documents` -> `documents` | Yes | Yes | 1.0 / True | — | `1.00` | 7,578.3 | Exact metrics from `Incident_Postmortem_2026_008_CDN.pdf#p2` |
| **Q06** | `documents` | `documents` -> `documents` | Yes | Yes | 1.0 / N/A | — | `1.00` | 6,049.8 | Exact DOCX citation (`page=None`) |
| **Q07** | `sql` | `sql` -> `sql` | Yes | Yes | — | 1.00 | `1.00` | 9,309.2 | `GROUP BY tier` returned exact `49 / 40 / 31` |
| **Q08** | `sql` | `sql` -> `both` | No | Yes | — | 0.00 | `0.00` | 4,946.4 | **429 quota** (`15 RPM` on `gemini-3.5-flash-lite`); deterministic fallback |
| **Q09** | `sql` | `sql` -> `both` | No | Yes | — | 1.00 | `1.00` | 9,899.6 | `classify_query` hit `429` -> safe `"both"` fallback -> SQL succeeded |
| **Q10** | `sql` | `sql` -> `sql` | Yes | Yes | — | 1.00 | `1.00` | 10,343.3 | Exact `INC-2026-019` (`SEV-1`, `EMP-015`) |
| **Q11** | `sql` | `sql` -> `sql` | Yes | Yes | — | 1.00 | `1.00` | 8,396.2 | Exact `dmca_strikes` breakdown (`13 / 9 / 3`) |
| **Q12** | `sql` | `sql` -> `sql` | Yes | Yes | — | 1.00 | `1.00` | 8,361.7 | Exact `fraud_overrides` count (`15`) |
| **Q13** | `both` | `both` -> `both` | Yes | Yes | 1.0 / True | 0.50 | `0.67` | 12,182.5 | Queried `biz.payouts` without joining `biz.creators` (`handle`, `kyc_status`) |
| **Q14** | `both` | `both` -> `both` | Yes | Yes | 1.0 / True | 0.00 | `0.00` | 5,770.2 | Docs succeeded (`p2`); SQL & synthesis hit **429 quota** (`15 RPM`) |
| **Q15** | `both` | `both` -> `both` | Yes | Yes | 1.0 / True | 0.00 | `1.00` | 7,271.6 | Docs succeeded (`2-hour`); SQL hit **429**, answer truthfully reported gap |
| **Q16** | `both` | `both` -> `both` | Yes | Yes | 1.0 / True | 0.00 | `1.00` | 7,577.3 | Docs succeeded; SQL hit **429**, answer truthfully reported gap |
| **Q17** | `both` | `both` -> `both` | Yes | Yes | 1.0 / True | 1.00 | `1.00` | 14,577.4 | Linked `4` incidents (`INC-2026-008`..`020`) + postmortem `EMP-015` |
| **Q18** | `direct` | `direct` -> `direct` | Yes | Yes | — | — | `N/A` | 4,365.2 | Conversational reply without running retrieval tools |
| **Q19** | `direct` | `direct` -> `direct` | Yes | Yes | — | — | `N/A` | 4,301.1 | Conversational reply without running retrieval tools |
| **Q20** | `missing_evidence` | `documents` -> `documents` | Yes | Yes | — | — | `Abst=True` | 6,759.7 | Correctly stated Q1 2024 EU retail sales do not exist |
| **Q21** | `missing_evidence` | `sql` -> `sql` | Yes | Yes | — | 0.00 | `Abst=True` | 7,542.8 | `cannot_answer` (no Bitcoin/Tokyo columns); zero hallucination |
| **Q22** | `missing_evidence` | `both` -> `both` | Yes | Yes | — | — | `Abst=True` | 8,981.8 | Confirmed handbook lacks crypto-stipend; reported SQL `429` error |

---

## 4. Deep-Dive Audit Against the 7 Required Criteria

### 4.1 Document Citations & Page Accuracy
- **Deterministic verification:** A direct database-to-PDF check across 20 chunks from `MWI_Creator_Monetization_Policy_v4.pdf` and `Q3_2026_Financial_Summary.pdf` verified **0/20 page mismatches** (`chunk.page` in `public.document_chunks` matched 1-based `pymupdf` page extraction 100%).
- **DOCX handling:** `Creator_Onboarding_Checklist.docx` preserves `page=None` (`Q06`) and never invents page numbers.
- **Finding:** Multi-part questions asking for two facts located on different pages of the same PDF (`Q03`, `Q04`) only retrieved a subset of pages within `RETRIEVAL_TOP_K=5`.

### 4.2 SQL Accuracy, Safety & Traceability
- **Read-only security verified live:** Attempting `DELETE FROM payouts`, `SELECT * FROM public.document_chunks`, and `SELECT * FROM pg_catalog.pg_roles` against `execute_read_only_sql()` all raised `ValueError` prior to DB execution.
- **Schema join limitation (`Q13`):** When `sql_question` mentions fields spanning two tables (`payouts` + `creators`), `answer_sql_question()` occasionally generates a single-table query (`biz.payouts` only) if the planner does not explicitly note the join requirement.
- **Date-window nuance (observed earlier in Milestone 3 smoke test):** `PAY-8801` was paid on `2026-10-05T10:00:00Z` for Q3 earnings; strict SQL `paid_at < '2026-10-01'` filters miss Q3-earned payouts settled in early October unless the prompt/schema guides on settlement dates.

### 4.3 LangGraph Router & Tool Selection
- **Router behavior:** Conditional routing (`START -> classify_query -> [search_documents | query_database | generate_final_answer] -> aggregate_evidence -> generate_final_answer`) executed **only** required tools on `20/22` cases (`100%` when Gemini classification succeeded).
- **Safe fallback:** On `Q08` and `Q09`, when classification failed with `429`, `_fallback_classification()` safely defaulted to `"both"` rather than dropping the query.

### 4.4 Cross-Source Findings Support
- `EvidenceRecord` items (`[DOC-1]..[DOC-k]`, `[SQL-1]`) preserved exact source metadata and executed SQL queries. Zero fabricated citation labels appeared in any of the 22 outputs (`citation_accuracy = 1.0`).

### 4.5 Hallucinations & Unsupported Conclusions
- All 3 unanswerable questions (`Q20`–`Q22`) abstained cleanly (`100%`).
- Partial failures (`Q03`, `Q04`, `Q15`, `Q16`) explicitly noted missing pages or failed SQL calls in `Executive summary` and `Limitations or missing evidence` rather than guessing.

### 4.6 Conflicting Sources Detection
- **Automated unit & graph verification:** `test_tool_c_analyze_evidence_detects_numeric_conflict` and `test_6_contradictory_doc_and_sql_flagged_as_conflict` verify deterministic computation of exact numeric differences (`-80,000.0`, `-16.0%`) between SQL results and document figures.
- **Limitation:** `analyze_evidence()` currently detects **numeric** discrepancies automatically; **semantic/compliance conflicts** (e.g., `kyc_status='PENDING'` vs. policy `VERIFIED`) rely on LLM reasoning during `generate_final_answer` unless explicit compliance rules are added.

### 4.7 Error Handling & Operational Reliability
- **Unit & Integration test suite:** `python -m compileall` + `pytest -v` passed **73/73** tests in `0.98s` (including all 10 orchestrator failure/edge scenarios).
- **Live quota bottleneck (`429 RESOURCE_EXHAUSTED`):** Sequential evaluation hit Gemini Free Tier `15 RPM` on `gemini-3.5-flash-lite` (while `gemini-3.8-flash` experienced `503`/`504` demand spikes), causing 6 `429` error cases (`Q08`, `Q09`, `Q14`–`Q16`, `Q22`). Because `invoke_with_fallback()` switches models immediately without waiting on `429` retry delays, back-to-back multi-step queries exhaust `15 RPM` quickly.

---

## 5. Prioritized Recommendations (Without Changing Working UI)

1. **Add `429` backoff inside `invoke_with_fallback()` (`src/llm.py`):** Mirror `src/embeddings.py` by parsing Google's `retryDelay` (`retry in Xs`) when all candidate models return `429`, rather than failing immediately during burst runs.
2. **Increase `RETRIEVAL_TOP_K` or add query decomposition/reranking (`5 -> 8`):** Multi-part document questions (`Q03`, `Q04`) missed relevant pages at `Top-K=5`; raising `RETRIEVAL_TOP_K` to `8` or adding multi-query retrieval improves multi-page recall.
3. **Add foreign-key hints to `format_schema_for_prompt()` (`src/sql_schema.py`):** Explicitly listing likely join keys (`payouts.creator_id -> creators.creator_id`, `payouts.approved_by -> employees.emp_id`) will prevent single-table omissions like `Q13`.
4. **Upgrade `analyze_evidence()` (`src/evidence_analysis.py`) with rule-based compliance checks & Milestone 3 comms/logs integration:** Flag `kyc_status != 'VERIFIED'` rows in `biz.payouts` deterministically and wire `src/comms_logs.py` (`emails`, `Slack`, `logs`) as optional LangGraph tools in the next iteration.
