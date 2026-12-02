# MWI RAG-Quest 2026 — Official Dataset Inventory

> **Verified Source Audit:** All file counts, table schemas, primary keys, timestamps, and identifier ranges below were observed directly from `data/` and compared against PostgreSQL `public.document_chunks` and `biz.*` on 2026-12-02.
> **Dataset Time Window (UTC):** `2026-07-01T00:00:00Z` through `2026-11-25T23:59:59Z`
> **Currency:** Indian Rupees (`INR` / `₹`)

---

## 1. High-Level Source Summary

| Source Category | Location | Format(s) | Files / Tables | Total Records | Citation Format |
|---|---|---|---|---:|---|
| **Documents** | `data/documents/` | `.pdf` (21), `.docx` (5), `.md` (3), `.txt` (2) | 30 files | 278 indexed chunks (`pgvector`) | `[DOC: filename#p<page>]` (or `#<section>`) |
| **SQLite Database** | `data/database/mwi_enterprise.db` | SQLite 3 (`.db`) | 11 tables | 3,299 rows | `[SQL: table_name:primary_key]` |
| **Logs** | `data/logs/` | `.log` (3), `.json` NDJSON (1), `.csv` (2) | 6 files | 43,000 log/event records (43,002 file lines) | `[LOG: filename:line_number]` |
| **Emails** | `data/emails/` | `.json` (1) + `.txt` attachments (2) | 3 files | 200 emails + 2 attachments | `[EMAIL: email_id]` |
| **Slack** | `data/slack/` | `.json` (3) | 3 files | 7 channels, 60 users, 650 messages | `[SLACK: message_id]` |

---

## 2. Source A — Unstructured Documents (`data/documents/`)

All 30 documents are indexed in PostgreSQL `public.document_chunks` (`vector(768)` via `gemini-embedding-001`):

- **PDFs (21 files, 1-based page metadata preserved):**
  - Security & Compliance: `Cloud_Configuration_Standard.pdf`, `Copyright_and_DMCA_Compliance_SOP.pdf`, `Data_Breach_Response_Playbook.pdf`, `Data_Retention_and_Audit_Logging_Policy.pdf`, `Information_Security_Onboarding_Guide.pdf`, `Trust_and_Safety_Anti_Fraud_Policy.pdf`, `Community_Guidelines_and_Transparency_Report.pdf`
  - Finance & Monetization: `MWI_Creator_Monetization_Policy_v4.pdf`, `Payment_Gateway_Integration_Spec.pdf`, `Q3_2026_Financial_Summary.pdf`, `Virtual_Currency_Economy_Design.pdf`
  - Engineering, Streaming & Incidents: `MWI_RTMP_Ingest_Architecture_v2.pdf`, `WebRTC_Low_Latency_SDK_Overview.pdf`, `Incident_Postmortem_2026_008_CDN.pdf`, `Incident_Postmortem_2026_012_Chat.pdf`
  - Operations & HR: `Diwali_Festive_Promo_Campaign_Brief.pdf`, `Employee_Handbook_2026.pdf`, `Moderation_Team_Shift_Schedule_Nov2026.pdf`, `Q1_2026_Town_Hall_Minutes.pdf`, `Q2_2026_Town_Hall_Minutes.pdf`
- **DOCX (5 files, reflowable—no fixed PDF page numbers):**
  - `Creator_Onboarding_Checklist.docx`, `PR_Crisis_Communication_Template.docx`, `Partner_Contract_Guidelines.docx`, `Talent_Agency_Partnership_Agreement_Template.docx`, `Vendor_SLA_Cloud_Hosting.docx`
- **Markdown & Text (5 files, section headings preserved):**
  - `internal_glossary_and_acronyms.md`, `release_checklist_q4_2026.md`, `sre_oncall_runbook.md`, `changelog_transcoder_v4.txt`, `support_escalation_contacts.txt`

---

## 3. Source B — SQLite Database (`data/database/mwi_enterprise.db`)

Direct comparison against PostgreSQL schema `biz` confirmed **100% row-count and column parity across all 11 tables** (`cols_match=True` on every table). For strict fidelity to organizer primary keys and zero migration drift, Milestone 3/5 database tools support read-only SQLite (`file:data/database/mwi_enterprise.db?mode=ro` + `PRAGMA query_only = ON`) directly alongside PostgreSQL.

| Table Name | Primary Key | Row Count | Columns | Observed UTC Timestamp / ID Range |
|---|---|---:|---|---|
| `agencies` | `agency_id` | 12 | `agency_id`, `name`, `contact_email`, `commission_pct`, `created_at` | `created_at`: `2026-07-01T08:00:00Z` .. `2026-08-05T15:20:00Z` |
| `channel_status` | `creator_id` | 120 | `creator_id`, `is_live`, `strike_count`, `discovery_throttle_flag`, `updated_by`, `updated_at` | `creator_id`: `CR-101` .. `CR-715` |
| `creators` | `creator_id` | 120 | `creator_id`, `handle`, `tier`, `watch_hours_q3`, `kyc_status`, `agency_id`, `ad_split_pct` | `creator_id`: `CR-101` .. `CR-715` |
| `dmca_strikes` | `strike_id` | 25 | `strike_id`, `creator_id`, `claimant`, `content_reference`, `issued_at`, `status` | `creator_id`: `CR-106` .. `CR-512` |
| `employees` | `emp_id` | 60 | `emp_id`, `name`, `role`, `department`, `email`, `manager_id`, `workstation_ip` | `emp_id`: `EMP-001` .. `EMP-060`; `10.42.1.10` .. `10.42.9.61` |
| `fraud_overrides` | `override_id` | 15 | `override_id`, `creator_id`, `analyst_id`, `reason`, `created_at` | `creator_id`: `CR-106` .. `CR-601` |
| `incidents` | `incident_id` | 12 | `incident_id`, `title`, `severity`, `detected_at`, `notified_at`, `owner_id` | `detected_at`: `2026-08-09T11:20:00Z` .. `2026-11-14T21:14:00Z` |
| `payouts` | `payout_id` | 300 | `payout_id`, `creator_id`, `gross_inr`, `platform_fee_inr`, `net_inr`, `status`, `approved_by`, `paid_at` | `PAY-*`, `creator_id`: `CR-101` .. `CR-715` |
| `projects` | `project_id` | 15 | `project_id`, `name`, `lead_emp_id`, `department`, `status`, `target_date` | `PRJ-*` |
| `role_permissions` | `perm_id` | 120 | `perm_id`, `emp_id`, `permission_scope`, `granted_at`, `revoked_at` | `granted_at`: `2026-07-01T00:00:00Z` .. `2026-10-13T01:48:19Z` |
| `transactions` | `txn_id` | 2,500 | `txn_id`, `viewer_id`, `creator_id`, `item_type`, `amount_inr`, `status`, `created_at` | `TXN-*`, `creator_id`: `CR-101` .. `CR-715` |

---

## 4. Source C — System, Security, Moderation, Payment & Ingest Logs (`data/logs/`)

Line numbers are **1-based file line numbers** (including line 1 CSV headers, so data rows in CSVs start at line `2`).

| Filename | Format | File Lines | Data Records | Observed Fields / Structure | UTC Timestamp Range |
|---|---|---:|---:|---|---|
| `auth_access.log` | Text log | 5,000 | 5,000 | `timestamp [AUTH] emp_id=... ip=... method=... status=...` | `2026-07-01T00:54:57Z` .. `2026-11-25T23:55:34Z` |
| `cloud_acl_audit.json` | JSON Lines (NDJSON) | 8,000 | 8,000 | `timestamp_utc`, `actor_ip`, `resource`, `action`, `status`, `details` | `2026-07-01T00:20:05Z` .. `2026-11-25T23:50:30Z` |
| `gifting_events.csv` | CSV (header line 1) | 10,001 | 10,000 | `timestamp_utc`, `viewer_id`, `viewer_created_at`, `viewer_ip`, `creator_id`, `item_type`, `amount_inr` | `2026-07-03T14:51:57Z` .. `2026-11-25T23:52:06Z` |
| `moderation_audit.log` | Text log | 5,000 | 5,000 | `timestamp [AUDIT] actor=... ip=... action=... target=...` | `2026-07-01T05:23:37Z` .. `2026-11-25T23:20:51Z` |
| `payment_gateway.csv` | CSV (header line 1) | 10,001 | 10,000 | `timestamp_utc`, `txn_id`, `gateway_ref`, `event_type`, `amount_inr`, `status`, `error_code` | `2026-10-01T01:08:32Z` .. `2026-11-25T23:07:20Z` |
| `rtmp_ingest.log` | Syslog text | 10,000 | 10,000 | `timestamp host process[pid]: message` | `2026-07-01T00:10:44Z` .. `2026-11-25T23:38:29Z` |

---

## 5. Source D — Corporate Emails & Attachments (`data/emails/`)

- `data/emails/emails.json`: **200 records** (`EM-0001` .. `EM-0200`), timestamp range `2026-07-02T09:00:00Z` .. `2026-11-25T22:00:00Z`.
  - Fields: `email_id`, `thread_id` (`THR-*`), `timestamp_utc`, `sender`, `recipients`, `cc`, `subject`, `body`, `attachments`.
- Attachments (`data/emails/attachments/`):
  - `dmca_notice_apex_audio_vortex.txt` (38 lines, linked to `EM-0018`, `2026-10-22T11:15:00Z`)
  - `hdfc_fraud_alert_nov17.txt` (37 lines, linked to `EM-0070`, `2026-11-17T16:20:00Z`)

---

## 6. Source E — Slack Workspace (`data/slack/`)

- `data/slack/channels.json`: **7 channels** (`CH-01` `#general` 100 msgs, `CH-02` `#infra-alerts` 120, `CH-03` `#eng-staging` 100, `CH-04` `#trust-and-safety` 100, `CH-05` `#mod-ops` 80, `CH-06` `#creator-partnerships` 80, `CH-07` `#incident-response` 70).
- `data/slack/users.json`: **60 users** (`U-001` .. `U-060`), each mapped to `emp_id` (`EMP-001` .. `EMP-060`), `name`, `display_name`, `role`, `department`, `email`, `is_admin`.
- `data/slack/messages.json`: **650 messages** (`SL-0001` .. `SL-0650`), `432` thread replies (`thread_ts` + `is_thread_reply`), timestamp range `2026-07-02T04:30:00Z` .. `2026-11-25T19:10:00Z`.

---

## 7. Cross-Source Identifiers & Relationships

- **Employees (`EMP-001`..`EMP-060`):** Join `employees.emp_id`, `incidents.owner_id`, `payouts.approved_by`, `projects.lead_emp_id`, `role_permissions.emp_id`, `fraud_overrides.analyst_id`, `auth_access.log` (`emp_id=`), `moderation_audit.log` (`actor=`), `slack/users.json` (`emp_id`), `emails.json` (`sender`/`recipients`), and document author/owner headers (`EMP-015`, `EMP-040`, etc.).
- **Workstation & Actor IPs (`10.42.*` vs. external IPs):** Join `employees.workstation_ip`, `auth_access.log` (`ip=`), `moderation_audit.log` (`ip=`), `cloud_acl_audit.json` (`actor_ip`), and `gifting_events.csv` (`viewer_ip`).
- **Creators & Agencies (`CR-*`, `AG-*`):** Join `creators.creator_id`, `creators.agency_id`, `agencies.agency_id`, `channel_status.creator_id`, `payouts.creator_id`, `transactions.creator_id`, `dmca_strikes.creator_id`, `fraud_overrides.creator_id`, `gifting_events.csv` (`creator_id`), `rtmp_ingest.log`, `moderation_audit.log` (`target=`), emails, and Slack.
- **Transactions & Payouts (`TXN-*`, `PAY-*`, `PGW-*`):** Join `transactions.txn_id` with `payment_gateway.csv` (`txn_id`, `gateway_ref`) and `payouts.payout_id`.
- **Incidents & Projects (`INC-*`, `PRJ-*`):** Join `incidents.incident_id` and `projects.project_id` across SQLite, postmortem PDFs, emails (`THR-*`), Slack threads (`thread_ts`), and logs.
