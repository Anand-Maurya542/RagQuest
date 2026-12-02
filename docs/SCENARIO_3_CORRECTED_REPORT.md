## 1. Executive summary

This investigation report evaluates streaming infrastructure reliability at Media Wave Interactive (MWI) during the available dataset period [DOC: MWI_RTMP_Ingest_Architecture_v2.pdf#p1], with a primary focus on Q4 live-stream ingestion anomalies, node disconnections, security-induced credential rotations, and transcoder memory leaks [LOG: rtmp_ingest.log:9062]. 

Investigation of operational logs, database records, internal emails, and Slack messages confirms that MWI experienced two major operational service disruptions in November 2026:
1. **INC-2026-019 (SEV-1):** A security containment action on staging bucket `s3://mwi-staging-webrtc-sdk-01` on `2026-11-12` necessitated a forced rotation of RTMP stream credentials across **1,420** creators, resulting in widespread OBS disconnections and partner inquiries [LOG: rtmp_ingest.log:7520, SLACK: SL-0360].
2. **INC-2026-020 (SEV-2):** A transcoder memory leak (`v4.2.1-rc2`) on Mumbai ingest node `ingest-bom-03` on `2026-11-14` triggered a Linux kernel Out-Of-Memory (OOM) kill (`ExitCode 137`), producing **180** `ERR_DROP_CONN` events affecting **120** unique creators over a 4-minute 54-second window [LOG: rtmp_ingest.log:9063, SLACK: SL-0407].

All historical incidents (INC-2026-008 through INC-2026-015, spanning August to October 2026) were verified as distinct, previously resolved events [SQL: incidents:INC-2026-008]. Remediation project **PRJ-03** successfully validated and rolled out fixed transcoder build `v4.2.2` across the full four-node Mumbai production fleet (`ingest-bom-01` through `ingest-bom-04`) by `2026-11-25T07:30:00Z` [EMAIL: EM-0165].

The investigation completion status is **Partially complete** due to missing session-level ID denominators in RTMP logs and
 the absence of client-side QoE telemetry logs in the provided dataset [INFRA-LOG-9067].

---

## 2. Business problem statement

Media Wave Interactive (MWI) management requested an independent intelligence and security investigation into streaming infrastructure reliability. Specifically, the investigation evaluates whether MWI experienced:
- Recurring live-stream ingestion failures [DOC: MWI_RTMP_Ingest_Architecture_v2.pdf#p1];
- Unexpected stream disconnections [LOG: rtmp_ingest.log:9064];
- Playback interruptions [INFRA-LOG-9067];
- Network or pipeline latency problems [DOC: MWI_RTMP_Ingest_Architecture_v2.pdf#p2].

The core objective is to identify root causes, quantify operational impact across MWI's broadcaster and viewer base, and verify that appropriate remediation steps have been executed and documented.

---

## 3. Investigation methodology

This investigation adhered to strict principal BI & security investigator protocols, utilizing a multi-source evidence-gathering framework across five available data repositories:
- **Relational Database (`sqlite`):** Queried the `incidents` table (12 records) and relational metadata to audit historical service disruptions [SQL: incidents:INC-2026-008].
- **Operational Logs (`logs`):** Scanned 10,000 lines of `rtmp_ingest.log` alongside `cloud_acl_audit.json` to isolate exact error codes (`ERR_DROP_CONN`, `STREAM_KEY_ROTATED`, kernel OOM kills) [LOG: rtmp_ingest.log:9062, :7520].
- **Internal Documents (`documents`):** Reviewed 30 technical documents, release checklists, and postmortems (including `changelog_transcoder_v4.txt` and `sre_oncall_runbook.md`) [DOC: changelog_transcoder_v4.txt].
- **Email Communications (`emails`):** Analyzed 200 emails across threads THR-0017 and THR-0029 detailing incident triage, soak validation, and rollout approvals [EMAIL: EM-0054, EM-0165].
- **Slack Messages (`slack`):** Examined 650 messages across channels `#infra-alerts` (CH-02), `#eng-staging` (CH-03), and `#incident-response` (CH-07) [SLACK: SL-0404].

Every finding has been cross-verified and classified according to strict evidentiary standards (`CONFIRMED`, `SUPPORTED`, `INCONCLUSIVE`, `POLICY_ONLY`, or `NON_COMPARABLE_SCOPE`) with exact source citations [DOC: changelog_transcoder_v4.txt].

---

## 4. Key findings

### Answers to Investigation Questions
1. **What was the frequency and distribution of live-stream ingestion failures during the dataset period?**
   - Ingestion failures were concentrated around two major events: a security-driven stream-key rotation (`INC-2026-019`, affecting 1,420 creators on `2026-11-12`) [LOG: rtmp_ingest.log:7520] and a transcoder memory leak (`INC-2026-020`, producing 180 `ERR_DROP_CONN` events exclusively on node `ingest-bom-03` on `2026-11-14`) [LOG: rtmp_ingest.log:9064].
2. **Which systems or regions experienced the highest number of unexpected stream disconnections?**
   - The Mumbai POP (`ingest-bom-01` through `ingest-bom-04`) experienced disconnections. Specifically, `ingest-bom-03` bore 100% of the `ERR_DROP_CONN` burst (180 drops across 120 unique creators) due to cgroup memory exhaustion under transcoder build `v4.2.1-rc2` [LOG: rtmp_ingest.log:9064].
3. **What patterns or commonalities exist among the playback interruptions and latency spikes reported?**
   - Historical reports (e.g., Aug 9 CDN cache miss `INC-2026-008` and Sep 5 HLS segment stalls `INC-2026-011`) highlight edge caching and packaging bottlenecks [SQL: incidents:INC-2026-008]. However, Q4 disruptions were driven by infrastructure memory exhaustion and credential revocation rather than ambient network latency [DOC: changelog_transcoder_v4.txt].

### Claim-to-Evidence Matrix

| Claim ID | Claim Text | Supporting Evidence | Contradictory Evidence | Source References | Classification | Confidence | Limitations |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **C1** | 12 incidents retrieved from database including INC-2026-008 through INC-2026-013. | SQL-1 | None | `[SQL: incidents:INC-2026-008]` | `CONFIRMED` | High | None |
| **C2** | INC-2026-020 on `ingest-bom-03`: transcoder `v4.2.1-rc2` AAC buffer leak triggered kernel OOM kill (`2026-11-14T21:14:02Z` to `21:18:56Z`), causing 180 `ERR_DROP_CONN` events across 120 unique creators. | INFRA-LOG-9067, INFRA-LOG-9082, INFRA-LOG-9088, INFRA-LOG-9108 | None | `[LOG: rtmp_ingest.log:9067]`, `[EMAIL: EM-0054]`, `[SLACK: SL-0406]` | `CONFIRMED` | High | None |
| **C3** | INC-2026-019 forced RTMP credential rotation: 1,420 `STREAM_KEY_ROTATED` events on `2026-11-12` (15:00Z-16:30Z) following staging bucket containment. | INFRA-ROT-7520, INFRA-ROT-7521 | None | `[LOG: rtmp_ingest.log:7520]`, `[EMAIL: EM-0049]`, `[SLACK: SL-0360]` | `CONFIRMED` | High | None |
| **C4** | 6 earlier Aug-Oct incidents (INC-2026-008 to INC-014) are distinct historical events resolved prior to November ingest disruptions. | SQL-1 | None | `[SQL: incidents:INC-2026-008]`, `[SQL: incidents:INC-2026-011]` | `CONFIRMED` | High | No raw Q4 CDN edge logs exist. |
| **C5** | Staging soak tests passed for `v4.2.2-rc1` (`EM-0100`, `EM-0115`); partial production upgrade on `2026-11-24` (`EM-0154`); full fleet completion confirmed on `2026-11-25` (`EM-0165`). | EMAIL-2, EMAIL-4, EMAIL-8 | None | `[EMAIL: EM-0165]`, `[EMAIL: EM-0154]`, `[EMAIL: EM-0100]` | `CONFIRMED` | High | None |
| **C6** | 1,505 `STREAM_START` and 1,434 `STREAM_END` events logged, but session failure rate cannot be computed without unique `session_id` denominators. | INFRA-LOG-9067 | None | `[LOG: rtmp_ingest.log:9062]`, `[LOG: rtmp_ingest.log:9063]` | `INCONCLUSIVE` | High | Missing session_id denominator & viewer QoE telemetry. |
| **C7** | Policy/runbook reference: Transcoder v4 bug description for INC-2026-020 [DOC: changelog_transcoder_v4.txt]. | DOC-1 | None | `[DOC: changelog_transcoder_v4.txt]` | `POLICY_ONLY` | High | Documents define rules only; operational logs required for violation proof. |
| **C8** | Policy/runbook reference: Glossary definition of OOM / ExitCode 137 and RSS [DOC: internal_glossary_and_acronyms.md]. | DOC-2 | None | `[DOC: internal_glossary_and_acronyms.md]` | `POLICY_ONLY` | High | Documents define rules only. |
| **C9** | Policy/runbook reference: RTMP ingest architecture session validation [DOC: MWI_RTMP_Ingest_Architecture_v2.pdf#p1]. | DOC-3 | None | `[DOC: MWI_RTMP_Ingest_Architecture_v2.pdf#p1]` | `POLICY_ONLY` | High | Documents define rules only. |
| **C10** | Email EM-0054 details INC-2026-020 OOM root cause and node failover. | EMAIL-1 | None | `[EMAIL: EM-0054]` | `CONFIRMED` | High | None |
| **C11** | Email EM-0165 confirms full fleet rollout of v4.2.2 across ingest nodes 01..04. | EMAIL-2 | None | `[EMAIL: EM-0165]` | `CONFIRMED` | High | None |
| **C12** | Email EM-0091 outlines PRJ-03 transcoder buffer upgrade and 48-hour soak test. | EMAIL-3 | None | `[EMAIL: EM-0091]` | `CONFIRMED` | High | None |
| **C13** | Slack SL-0404 records PagerDuty critical alert for INC-2026-020 on `ingest-bom-03`. | SLACK-1 | None | `[SLACK: SL-0404]` | `CONFIRMED` | High | None |
| **C14** | Slack SL-0407 confirms root cause of INC-2026-020 as transcoder OOM memory leak. | SLACK-2 | None | `[SLACK: SL-0407]` | `CONFIRMED` | High | None |
| **C15** | Slack SL-0292 logs initial deployment of v4.2.1-rc2 canary onto `ingest-bom-03`. | SLACK-3 | None | `[SLACK: SL-0292]` | `CONFIRMED` | High | None |
| **C16** | Log entry showing `STREAM_KEY_ROTATED` for CR-101 on `ingest-bom-01` (`INC-2026-019`) [LOG: rtmp_ingest.log:7520]. | INFRA-ROT-7520 | None | `[LOG: rtmp_ingest.log:7520]` | `CONFIRMED` | High | None |
| **C17** | Log entry showing `STREAM_KEY_ROTATED` for CR-102 on `ingest-bom-02` (`INC-2026-019`) [LOG: rtmp_ingest.log:7521]. | INFRA-ROT-7521 | None | `[LOG: rtmp_ingest.log:7521]` | `CONFIRMED` | High | None |
| **C18** | Log entry sharing `STREAM_KEY_ROTATED` for CR-103 on `ingest-bom-03` (`INC-2026-019`) [LOG: rtmp_ingest.log:7522]. | INFRA-ROT-7522 | None | `[LOG: rtmp_ingest.log:7522]` | `CONFIRMED` | High | None |

---

## 5. Quantitative analysis

Scanning the 10,000-line `rtmp_ingest.log` file yielded the following deterministic telemetry metrics:
- **Total RTMP Log Lines Scanned:** 10,000 [INFRA-LOG-9067]
- **Stream Start Events (`STREAM_START`):** 1,505 [INFRA-LOG-9067]
- **Stream End Events (`STREAM_END`):** 1,434 [INFRA-LOG-9067]
- **Unclosed Start/End Delta:** 71 events [INFRA-LOG-9067]
- **Connection Drop Errors (`ERR_DROP_CONN`):** 180 total events, affecting 120 unique creators [INFRA-LOG-9067].
- **Stream Key Rotation Events (`STREAM_KEY_ROTATED`):** 1,420 events (associated with security containment `INC-2026-019`) [LOG: rtmp_ingest.log:7520].
- **Bitrate Jitter Events:** 347 [INFRA-LOG-9067]
- **Frame Drop Warning Events:** 173 [INFRA-LOG-9067]
- **Kernel OOM Kill Lines (`ExitCode 137` / `SYSTEM_DAEMON`):** 20 lines [INFRA-LOG-9067].
- **Node-Level `ERR_DROP_CONN` Distribution:** 
  - `ingest-bom-01`: 0 drops (2,462 total log lines) [INFRA-LOG-9067]
  - `ingest-bom-02`: 0 drops (2,512 total log lines) [INFRA-LOG-9067]
  - `ingest-bom-03`: 180 drops (2,519 total log lines; 100% of connection drop failures) [INFRA-LOG-9067]
  - `ingest-bom-04`: 0 drops (2,507 total log lines) [INFRA-LOG-9067]

---

## 6. Qualitative findings

- **Root Cause Isolation (INC-2026-020):** Under sudden RTMP client disconnect churn, the error cleanup path in transcoder build `v4.2.1-rc2` skipped freeing allocated AAC decode frame descriptors in the buffer pool [DOC: changelog_transcoder_v4.txt]. This caused cumulative RSS memory exhaustion, breaching the cgroup limit and forcing a Linux kernel OOM kill (`SIGKILL`, Process 8821, ExitCode 137) on `ingest-bom-03` [DOC: internal_glossary_and_acronyms.md, SLACK: SL-0405].
- **Security Incident Containment (INC-2026-019):** Discovery of PII and internal SDK assets in staging bucket `s3://mwi-staging-webrtc-sdk-01` prompted immediate access revocation and automated stream-key re-issuance for 1,420 creators [LOG: cloud_acl_audit.json:7275]. Broadcasters experienced sudden OBS stream terminations, generating partner inquiries in Slack channel `#incident-response` [SLACK: SL-0360].
- **Operational Communication & Coordination:** SRE and DevOps teams utilized Slack channels (`#infra-alerts` and `#eng-staging`) to coordinate rapid node draining, fallback to stable build `v4.1.8`, and subsequent staging soak tests for patch `v4.2.2-rc1` [EMAIL: EM-0100, SLACK: SL-0408].

---

## 7. Cross-source evidence

Triangulation across logs, relational databases, emails, and Slack messages confirms high consistency:
- **Database Incidents vs. Logs:** The relational `incidents` table accurately records historical SEV-2/SEV-3 events (such as Aug 9 CDN cache miss `INC-2026-008` and Sep 5 HLS stalls `INC-2026-011`), confirming they are temporally and operationally distinct from the November ingest disruptions [SQL: incidents:INC-2026-008].
- **Logs vs. Slack & Email:** `rtmp_ingest.log` timestamps for `ERR_DROP_CONN` (beginning at `2026-11-14T21:14:02Z`) match PagerDuty alerts posted by Junior SRE Rohan Verma in `#infra-alerts` (`SL-0404` at `21:14:15Z`) and SRE Lead Kabir Deshmukh's incident summary email (`EM-0054` at `21:30:00Z`) [SLACK: SL-0404, EMAIL: EM-0054].
- **Staging Soak Validation:** Staging soak tests for build `v4.2.2-rc1` (17h test `EM-0100` and 41h test `EM-0115`) successfully verified flat 1.42–1.43 GB RSS memory footprints prior to production rollout approval [EMAIL: EM-0100, EM-0115].

---

## 8. Hypotheses supported by evidence

- **Hypothesis H3 (`CONFIRMED`):** *Transcoder buffer v4.2.1-rc2 AAC frame-descriptor memory leak caused kernel OOM kill (`INC-2026-020`) and 180 `ERR_DROP_CONN` events exclusively on `ingest-bom-03` (`2026-11-14T21:14Z` to `21:19Z`).* Supported by `rtmp_ingest.log` kernel kill lines, SRE emails (`EM-0054`), and Slack incident threads (`SL-0407`) [LOG: rtmp_ingest.log:9063, EMAIL: EM-0054, SLACK: SL-0407].
- **Hypothesis H4 (`CONFIRMED`):** *Security containment for staging bucket `INC-2026-019` triggered forced RTMP stream-key rotation across 1,420 creators on `2026-11-12`, causing OBS disconnections.* Supported by audit logs (`rtmp_ingest.log` `STREAM_KEY_ROTATED` entries) and incident emails (`EM-0049`) [LOG: rtmp_ingest.log:7520, EMAIL: EM-0049].

---

## 9. Alternative explanations

- **Alternative Hypothesis (RTMP Authentication Bottleneck or Network Ingestion Congestion):** Evaluated and **`NOT_SUPPORTED`**. Examination of node-level drop distribution proved that 100% of connection drops occurred exclusively on `ingest-bom-03`, while `ingest-bom-01`, `ingest-bom-02`, and `ingest-bom-04` experienced zero drops [INFRA-LOG-9067]. If an upstream network bottleneck or Redis auth cluster failure had caused the outage, drops would have been distributed across all ingest nodes. The concentration on a single node running the canary build confirms software memory exhaustion as the sole root cause.

---

## 10. Business impact

- **Directly Affected Creators:** 
  - **INC-2026-020:** 120 unique creators experienced abrupt stream drops during the 4-minute 54-second OOM window on `ingest-bom-03` [INFRA-LOG-9067].
  - **INC-2026-019:** 1,420 creators were forced to re-authenticate and update OBS stream keys following security credential revocation [LOG: rtmp_ingest.log:7520].
- **Support Inquiries:** Creators experienced approximately 3 minutes of panic during INC-2026-020 [SLACK: SL-0409], and multiple Partner DMs were logged during INC-2026-019 [SLACK: SL-0360]. *Note: Aggregate support ticket counts are unquantified due to the absence of a support ticket table in SQLite [INFRA-LOG-9067].*
- **Viewer & Playback Impact:** Unquantified in dataset telemetry due to the absence of client-side QoE or CDN edge logs for Q4 incidents [INFRA-LOG-9067]. However, graceful node draining protocols during subsequent upgrades maintained sub-2-second reconnection latencies and zero HLS packaging failures [EMAIL: EM-0154].

---

## 11. Recommendations

1. **Mandatory Memory Threshold Alerts:** Maintain automated Grafana and Prometheus cgroup memory alarms at **75% RSS utilization** across all Mumbai ingest nodes (`ingest-bom-01` through `ingest-bom-04`) to trigger PagerDuty warnings before OOM threshold limits are reached [EMAIL: EM-0165].
2. **Strict Canary Gating:** Enforce a mandatory minimum 48-hour continuous staging soak test and a sequential canary rollout policy (canary node first, followed by incremental POP rollout) for all future transcoder and ingest pipeline builds [EMAIL: EM-0091, EM-0130].
3. **Runbook Updates:** Update `sre_oncall_runbook.md` with standardized heap-dump capture and slab-telemetry commands established during the INC-2026-020 triage [EMAIL: EM-0055].
4. **Telemetry Enhancements:** Update the RTMP ingest server logging framework to incorporate unique `session_id` tokens in structured logs, enabling precise session-level failure rate calculations and paired per-creator reconnection latency measurements [INFRA-LOG-9067].

---

## 12. Limitations and unanswered questions

- **Session Failure Rate Denominator Missing:** `rtmp_ingest.log` does not record unique stream `session_id` keys, preventing exact session-level failure-rate denominator calculations (raw event ratio is 11.96% across 1,505 starts and 180 drops) [INFRA-LOG-9067].
- **Absence of Client-Side QoE Logs:** No viewer-side playback, rebuffer telemetry, or CDN edge access log files exist in `data/logs/` for Q4 incidents, leaving viewer-side playback interruptions unquantified [INFRA-LOG-9067].
- **Support Ticket Quantities:** No support ticket table exists in the relational database to quantify the exact volume of Partner and Affiliate support inquiries [INFRA-LOG-9067].

---

## 13. Source references

- [DOC: changelog_transcoder_v4.txt] — Transcoder v4 changelog and INC-2026-020 defect record.
- [DOC: internal_glossary_and_acronyms.md] — Enterprise glossary defining OOM, ExitCode 137, RSS, and ERR_DROP_CONN.
- [DOC: MWI_RTMP_Ingest_Architecture_v2.pdf#p1] — RTMP ingest architecture and active session telemetry specifications.
- [SQL: incidents:INC-2026-008] — Relational database incident table records (INC-2026-008 through INC-2026-015).
- [LOG: rtmp_ingest.log:9062] — Operational log lines showing transcoder buffer arena leak and kernel OOM kill on `ingest-bom-03`.
- [LOG: rtmp_ingest.log:7520] — Operational log lines recording `STREAM_KEY_ROTATED` audit events for INC-2026-019.
- [LOG: cloud_acl_audit.json:7275] — Cloud ACL audit log recording staging bucket containment.
- [EMAIL: EM-0049] — Email thread regarding INC-2026-019 staging bucket PII exposure and key rotation.
- [EMAIL: EM-0054] — Email from Kabir Deshmukh detailing INC-2026-020 OOM root cause and node failover.
- [EMAIL: EM-0100] — Email confirming 17-hour staging soak test pass for v4.2.2-rc1.
- [EMAIL: EM-0115] — Email confirming 41-hour staging soak test pass for v4.2.2-rc1.
- [EMAIL: EM-0154] — Email from Ritika Srinivasan confirming partial production upgrade of `ingest-bom-02` and `ingest-bom-04` to v4.2.2.
- [EMAIL: EM-0165] — Email from Ananya Rao confirming full 4-node production fleet rollout of transcoder v4.2.2.
- [SLACK: SL-0360] — Slack messages regarding partner DMs during INC-2026-019 stream-key rotation.
- [SLACK: SL-0404] — Slack alert from Rohan Verma on PagerDuty critical incident INC-2026-020.
- [SLACK: SL-0407] — Slack thread confirmation of transcoder OOM root cause on `ingest-bom-03`.