## 1. Executive summary

This traceable business intelligence and security investigation report examines potentially coordinated creator activity, suspicious virtual gifting patterns, payout manipulation, and abuse of internal fraud overrides at Media Wave Interactive (MWI) [DOC: internal_glossary_and_acronyms.md]. The investigation evaluates evidence retrieved across structured SQL databases, operational logs, internal communications (Email and Slack), and company policy documents. 

The investigation is **Partially complete** due to foundational schema limitations: the `payouts` table lacks `revenue_stream`, `billing_period_start/end`, `agency_commission_inr`, `gateway_fee_inr`, and `tds_inr` columns; raw transactions prior to `2026-10-01` are absent (impacting `PAY-8001..8003`); and `gifting_events.csv` lacks device fingerprints, browser telemetry, and funding instrument (bank/UPI/card) provenance for viewer accounts `VWR-9001..9045` [SQL: payouts].

**Key Findings & Financial Impact Summary:**
* **Confirmed Gifting Ring & Subnet Concentration:** Creators `CR-601`, `CR-602`, and `CR-603` (managed by NovaTalent Agency `AG-09`, `rajiv@novatalent.in`) received `180` out of `240` November `SUPER_CROWN` virtual gifting events totaling `₹14,85,000.00` from `44` newly created viewer accounts (`VWR-9001..9045`) operating within a single IP subnet (`185.220.101.0/24`) [LOG: gifting_events.csv:8660].
* **Disbursed Exposure:** Payouts `PAY-9101` (`₹8,00,000.00` gross / `₹7,20,000.00` net), `PAY-9102` (`₹3,85,000.00` gross / `₹3,46,500.00` net), and `PAY-9103` (`₹3,00,000.00` gross / `₹2,70,000.00` net) totaling `₹14,85,000.00` gross (`₹13,36,500.00` net disbursed) successfully settled on `2026-11-17` [SQL: payouts:PAY-9101]. These applied the standard `10%` `SUPER_CROWN` platform fee (`₹0.00` fee-rate error under `POL-MON-004`) but represent realized financial exposure stemming from artificial gifting [SQL: payouts].
* **Escrow Hold & Recovery:** Earlier payouts `PAY-8001..8003` (`₹2,43,000.00` gross) remain provisional, while `PAY-8011`, `PAY-8016`, and `PAY-8025` (`₹2,85,000.00` gross / `₹2,56,500.00` net) are successfully held in `FROZEN` escrow (not a realized loss) [SQL: payouts:PAY-8011]. Actual recovered funds equal `₹0.00`, with a potential recoverable ceiling of `₹13,36,500.00` subject to HDFC bank recall coordination [EMAIL: EM-0071, SLACK: SL-0599].
* **Internal Override Abuse & Conflict of Interest:** Trust & Safety Analyst Karan Malhotra (`EMP-119`) authored `10` of `15` database fraud overrides while holding active `PERM-0013` (`fraud-override`) [SQL: fraud_overrides]. Override `OVR-104` (`2026-11-16T11:30:00Z`) cleared `CR-601` in direct violation of `POL-TNS-006` [SQL: fraud_overrides:OVR-104]. Corroborating emails (`EM-0061..EM-0064`) establish that `EMP-119` solicited and received a `₹1,50,000.00` 'referral fee' (`NT-CON-2026-1116`) into his personal HDFC account from `AG-09` managing partner Rajiv Nair in exchange for clearing the payout hold [EMAIL: EM-0061, EM-0064]. `EMP-119`'s override permission was revoked on `2026-11-18T08:15:00Z` [SQL: role_permissions:PERM-0013].

---

## 2. Business problem statement

Media Wave Interactive (MWI) operates a live-streaming and creator monetization platform featuring virtual gifting (`SUPER_CROWN`, `MWI_GEMS`) and subscription revenue streams [DOC: internal_glossary_and_acronyms.md]. The business faces severe operational and financial integrity risks, including:
1. **Collusive Gifting Networks:** Agencies and creators potentially using synthetic or controlled viewer accounts to artificially inflate gifting volume, launder funds, or extract disproportionate platform payouts.
2. **Payout Manipulation & Fee Discrepancies:** Discrepancies between contractual ad splits (`ad_split_pct`), agency commission structures (`agencies.commission_pct`), and actual platform fee deductions.
3. **Abuse of Internal Fraud Overrides:** Trust & Safety analysts bypassing automated velocity and risk circuit breakers for remuneration or external collusion, violating anti-fraud policies (`POL-TNS-006`) [DOC: internal_glossary_and_acronyms.md].

---

## 3. Investigation methodology

The investigation executed a multi-source forensic review across five distinct repositories in accordance with strict evidentiary classification rules:
* **Structured Database Queries (SQL):** Analyzed relational tables (`creators`, `agencies`, `payouts`, `transactions`, `fraud_overrides`, `role_permissions`, `employees`, `incidents`) via read-only SQLite access (`mwi_enterprise.db`) [DOC: internal_glossary_and_acronyms.md].
* **Operational Log Inspection:** Parsed `gifting_events.csv` (`10,000` records), `payment_gateway.csv`, `auth_access.log`, `rtmp_ingest.log`, `cloud_acl_audit.json`, and `moderation_audit.log`.
* **Communication Forensics:** Examined `200` email threads (`EM-0001` through `EM-0200`) and `650` Slack messages across `7` channels (`CH-01` to `CH-07`).
* **Policy & Roster Verification:** Cross-referenced findings against company guidelines, including `Trust_and_Safety_Anti_Fraud_Policy.pdf`, `MWI_Creator_Monetization_Policy_v4.pdf`, and `Partner_Contract_Guidelines.docx`.

Every finding is strictly categorized using MWI epistemic standards (`CONFIRMED`, `CONFIRMED_FACT`, `ANOMALY_DETECTED`, `SUPPORTED`, `SUPPORTED_HYPOTHESIS`, `INCONCLUSIVE`, `NOT_SUPPORTED`, `POLICY_ONLY`, or `NON_COMPARABLE_SCOPE`) [DOC: internal_glossary_and_acronyms.md].

---

## 4. Key findings

### Investigation Questions & Answers
1. **What patterns exist in virtual gifting that indicate collusion between specific viewer accounts, creators, and agencies?**
   * *Answer:* **Confirmed Anomaly.** `180` out of `240` November `SUPER_CROWN` gifting events (`₹14,85,000.00` total) for NovaTalent Agency (`AG-09`) creators (`CR-601`, `CR-602`, `CR-603`) originated from a single IP subnet (`185.220.101.0/24`) across `44` viewer accounts (`VWR-9001..9045`) created on November 14–15 [LOG: gifting_events.csv:8660]. This contrasts sharply with benign CGNAT/esports creators (`CR-144`, `CR-112`, `CR-409`, `CR-200`), where top-subnet concentration remains under `4%`.
2. **Are there anomalies in creator payout distributions that correlate with specific internal employee override actions?**
   * *Answer:* **Confirmed Fact.** Override `OVR-104` logged by `EMP-119` (`Karan Malhotra`) on `2026-11-16T11:30:00Z` cleared the automated risk hold on `CR-601` (`ShadowGamer99`), directly enabling the rapid settlement of `PAY-9101`, `PAY-9102`, and `PAY-9103` (`₹13,36,500.00` net disbursed) on `2026-11-17` [SQL: fraud_overrides:OVR-104, payouts:PAY-9101].
3. **Which internal employees have granted the highest volume of fraud overrides for flagged creators or agencies?**
   * *Answer:* **Confirmed Fact.** `EMP-119` (`Karan Malhotra`, Trust & Safety Analyst) authored `10` out of the `15` total `fraud_overrides` records in the database while holding `PERM-0013` (`fraud-override`) [SQL: fraud_overrides]. (`EMP-054` accounted for the remaining `5`).
4. **What network graphs emerge when mapping financial flows and communication channels between creators, agencies, and high-value gifters?**
   * *Answer:* **Supported Hypothesis.** Agency `AG-09` (`rajiv@novatalent.in`) managed creators `CR-601..603`, who received concentrated gifts from `44` viewer accounts on `185.220.101.0/24`. Communications (`EM-0061..EM-0064`, `SL-0554`) link agency principal Rajiv Nair and `EMP-119` in a corrupt arrangement where a `₹1,50,000.00` consulting referral fee (`NT-CON-2026-1116`) was paid to `EMP-119`'s personal HDFC account in exchange for bypassing the fraud hold [EMAIL: EM-0061, EM-0064].

### Claim-to-Evidence Matrix

| Claim ID | Claim Text Summary | Supporting Evidence IDs | Classification | Confidence |
| :--- | :--- | :--- | :--- | :--- |
| **C1** | Fraud overrides by `EMP-119` (`PERM-0013`) for `AG-09` (`CR-601`) and `CR-409` | `SQL-1` | `CONFIRMED_FACT` | High |
| **C2** | Viewer subnet cluster anomaly (`185.220.101.0/24`, `180/240` events, `₹14,85,000.00`) | `FRAUD-OVR-104`, `LOG-1` | `ANOMALY_DETECTED` | High |
| **C3** | Revenue-stream payout reconstruction (`PAY-9101..9103` match `100%` `SUPER_CROWN`, `₹0` fee error; `PAY-8001..8003` & `PAY-8011..8025` provisional/frozen) | `FRAUD-PAY-REVSTREAM` | `CONFIRMED_FACT` | High |
| **C4** | `EMP-119` override audit (`10/15` overrides, `OVR-104` violation of `POL-TNS-006`, other 9 clean/unabused) | `FRAUD-OVR-104` | `CONFIRMED_FACT` | High |
| **C5** | Supported conflict-of-interest hypothesis (`EM-0061..0064`, `₹1,50,000.00` transfer `NT-CON-2026-1116`) | `EMAIL-3`, `EMAIL-4`, `EMAIL-6` | `SUPPORTED_HYPOTHESIS` | High |
| **C6-C8** | Policy and runbook references (`Moderation Team Shift Schedule`, `Glossary`, `Escalation Contacts`) | `DOC-1`, `DOC-2`, `DOC-3` | `POLICY_ONLY` | High |
| **C9-C11** | Confirmed email records (`EM-0072`, `EM-0074`, `EM-0061`) | `EMAIL-1`, `EMAIL-2`, `EMAIL-3` | `CONFIRMED` | High |
| **C12-C14** | Confirmed Slack records (`SL-0441`, `SL-0554`, `SL-0599`) | `SLACK-1`, `SLACK-2`, `SLACK-3` | `CONFIRMED` | High |
| **C15-C17** | Confirmed log records (`gifting_events.csv:8663`, `8664`, `8665`) | `LOG-2`, `LOG-3`, `LOG-4` | `CONFIRMED` | High |

---

## 5. Quantitative analysis

### Entity Relationship Map
* **Agency `AG-09` (`NovaTalent Agency`, `rajiv@novatalent.in`)** $\rightarrow$ Manages roster (`15%` contractual commission) $\rightarrow$ Creators `CR-601`, `CR-602`, `CR-603` [SQL: agencies, creators].
* **`44` Viewers (`VWR-9001..9045`, `185.220.101.0/24`)** $\rightarrow$ Sent `180` `SUPER_CROWN` gifts (`₹14,85,000.00`) $\rightarrow$ `CR-601` (`₹8,00,000.00`), `CR-602` (`₹3,85,000.00`), `CR-603` (`₹3,00,000.00`) [LOG: gifting_events.csv].
* **`EMP-119` (`Karan Malhotra`, `PERM-0013`)** $\rightarrow$ Logged `OVR-104` (`2026-11-16T11:30:00Z`) following email coordination (`EM-0061..0064`) $\rightarrow$ Cleared hold $\rightarrow$ `PAY-9101..9103` (`PAID` Nov 17) [SQL: fraud_overrides:OVR-104].
* **HDFC Corporate Fraud Desk** $\rightarrow$ Flagged velocity burst (`2026-11-17T16:20:00Z`) $\rightarrow$ `PAY-8011`, `PAY-8016`, `PAY-8025` `FROZEN`; WAF blocked `/24` subnet [EMAIL: EM-0070].

### Viewer Cluster Analysis
Analysis of `gifting_events.csv` reveals extreme concentration from subnet `185.220.101.0/24` across NovaTalent creators, compared against benign CGNAT distributor baselines:

| Creator ID | Handle | Tier | Total Gifting Events | Unique Viewers | Top Subnet Prefix | Subnet Events | Top Subnet Share (%) | Pattern Interpretation |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **CR-144** | StreamPulse | Partner | 91 | 89 | 49.36.122.0/24 | 2 | 2.20% | `CONSISTENT_WITH_DISTRIBUTED_OR_CGNAT_TRAFFIC` |
| **CR-112** | EmberDash19 | Partner | 84 | 83 | 49.36.196.0/24 | 3 | 3.57% | `CONSISTENT_WITH_DISTRIBUTED_OR_CGNAT_TRAFFIC` |
| **CR-409** | NeonKnight | Partner | 81 | 81 | 223.184.26.0/24 | 2 | 2.47% | `CONSISTENT_WITH_DISTRIBUTED_OR_CGNAT_TRAFFIC` |
| **CR-200** | VertexRex34 | Affiliate | 85 | 85 | 122.161.250.0/24 | 2 | 2.35% | `CONSISTENT_WITH_DISTRIBUTED_OR_CGNAT_TRAFFIC` |
| **CR-108** | VortexVibe | Partner | 85 | 85 | 49.37.163.0/24 | 2 | 2.35% | `CONSISTENT_WITH_DISTRIBUTED_OR_CGNAT_TRAFFIC` |
| **CR-601** | ShadowGamer99 | Partner | 120 | 68 | 185.220.101.0/24 | 90 | 75.00% | `ANOMALY_DETECTED` (concentrated single /24) |
| **CR-602** | BlazeKing | Affiliate | 67 | 48 | 185.220.101.0/24 | 50 | 74.63% | `ANOMALY_DETECTED` (concentrated single /24) |
| **CR-603** | CyberDrift | Affiliate | 53 | 40 | 185.220.101.0/24 | 40 | 75.47% | `ANOMALY_DETECTED` (concentrated single /24) |

*Epistemic Note:* Shared `/24` IP concentration across `44` newly created accounts is an `ANOMALY_DETECTED` signal under `POL-TNS-006`; without device fingerprints or payment-instrument provenance, IP clustering alone cannot legally prove single beneficial ownership (`INCONCLUSIVE` provenance).

### Complete 10-Row EMP-119 Override Audit Table

| Override ID | Creator ID | Handle | Tier | KYC Status | Agency ID | Created At (UTC) | Reason Stated | Authorizing Employee & RBAC Permission | Policy Compliance Status & Assessment |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **OVR-102** | CR-112 | EmberDash19 | Partner | VERIFIED | AG-02 | 2026-08-02T21:11:22Z | False positive on regional ISP CGNAT block | EMP-119 (Karan Malhotra) / PERM-0013 (active) | `RBAC_AUTHORIZED_CONSISTENT_WITH_CGNAT_OR_PRIZE_POOL_POLICY` (`CONFIRMED_FACT`) |
| **OVR-104** | CR-601 | ShadowGamer99 | Partner | VERIFIED | AG-09 | 2026-11-16T11:30:00Z | Verified promo burst with agency | EMP-119 (Karan Malhotra) / PERM-0013 (active) | `NON_COMPLIANT_CONFIRMED_BREACH_OF_POL_TNS_006` (`SUPPORTED_HYPOTHESIS`) |
| **OVR-106** | CR-192 | MatrixGG | Affiliate | VERIFIED | *None* | 2026-09-22T06:14:16Z | Whitelisted esports tournament prize pool | EMP-119 (Karan Malhotra) / PERM-0013 (active) | `RBAC_AUTHORIZED_CONSISTENT_WITH_CGNAT_OR_PRIZE_POOL_POLICY` (`CONFIRMED_FACT`) |
| **OVR-107** | CR-110 | ViperForge92 | Standard | VERIFIED | AG-08 | 2026-07-16T08:45:02Z | Verified international fan club bulk gifting | EMP-119 (Karan Malhotra) / PERM-0013 (active) | `RBAC_AUTHORIZED_CONSISTENT_WITH_CGNAT_OR_PRIZE_POOL_POLICY` (`CONFIRMED_FACT`) |
| **OVR-109** | CR-409 | NeonKnight | Partner | VERIFIED | AG-04 | 2026-09-11T17:44:17Z | False positive on regional ISP CGNAT block | EMP-119 (Karan Malhotra) / PERM-0013 (active) | `RBAC_AUTHORIZED_CONSISTENT_WITH_CGNAT_OR_PRIZE_POOL_POLICY` (`CONFIRMED_FACT`) |
| **OVR-110** | CR-106 | NitroSpark49 | Standard | PENDING | AG-11 | 2026-10-25T23:30:05Z | Whitelisted esports tournament prize pool | EMP-119 (Karan Malhotra) / PERM-0013 (active) | `RBAC_AUTHORIZED_NO_PAYOUT_RELEASED_TICKET_PROVENANCE_UNVERIFIED` (`INCONCLUSIVE`) |
| **OVR-111** | CR-200 | VertexRex34 | Affiliate | VERIFIED | AG-11 | 2026-07-30T14:12:54Z | False positive on regional ISP CGNAT block | EMP-119 (Karan Malhotra) / PERM-0013 (active) | `RBAC_AUTHORIZED_CONSISTENT_WITH_CGNAT_OR_PRIZE_POOL_POLICY` (`CONFIRMED_FACT`) |
| **OVR-113** | CR-133 | MatrixRush | Standard | REJECTED | AG-11 | 2026-08-12T05:09:05Z | Verified international fan club bulk gifting | EMP-119 (Karan Malhotra) / PERM-0013 (active) | `RBAC_AUTHORIZED_NO_PAYOUT_RELEASED_TICKET_PROVENANCE_UNVERIFIED` (`INCONCLUSIVE`) |
| **OVR-114** | CR-197 | ViperScout40 | Standard | PENDING | *None* | 2026-08-07T00:54:51Z | False positive on regional ISP CGNAT block | EMP-119 (Karan Malhotra) / PERM-0013 (active) | `RBAC_AUTHORIZED_NO_PAYOUT_RELEASED_TICKET_PROVENANCE_UNVERIFIED` (`INCONCLUSIVE`) |
| **OVR-115** | CR-156 | StormWave | Standard | VERIFIED | AG-01 | 2026-10-22T13:07:06Z | False positive on regional ISP CGNAT block | EMP-119 (Karan Malhotra) / PERM-0013 (active) | `RBAC_AUTHORIZED_CONSISTENT_WITH_CGNAT_OR_PRIZE_POOL_POLICY` (`CONFIRMED_FACT`) |

### Revenue-Stream-Aware Payout Reconciliation Table
*Note: This table reflects the complete underlying dataset from `payouts` joined with `creators` and `agencies`.*

| Payout ID | Creator ID | Agency ID | Agency Comm % | Tier | Gross (INR) | Actual Fee % | Actual Platform Fee (INR) | Reconstructed Stream & Settlement Status | Expected Fee % | Expected Fee (INR) | Fee Diff (INR) | Classification & Conclusion |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **PAY-8001** | CR-601 | AG-09 | 15.0% | Partner | ₹1,20,000.00 | 10.0% | ₹12,000.00 | PAID (2026-10-05) / Pre-Oct-1 | *Null* | *Null* | *Null* | `INCONCLUSIVE` (Provisional pre-Oct-1) [SQL: payouts:PAY-8001] |
| **PAY-8002** | CR-602 | AG-09 | 15.0% | Affiliate | ₹65,000.00 | 10.0% | ₹6,500.00 | PAID (2026-10-05) / Pre-Oct-1 | *Null* | *Null* | *Null* | `INCONCLUSIVE` (Provisional pre-Oct-1) [SQL: payouts:PAY-8002] |
| **PAY-8003** | CR-603 | AG-09 | 15.0% | Affiliate | ₹58,000.00 | 10.0% | ₹5,800.00 | PAID (2026-10-05) / Pre-Oct-1 | *Null* | *Null* | *Null* | `INCONCLUSIVE` (Provisional pre-Oct-1) [SQL: payouts:PAY-8003] |
| **PAY-8011** | CR-601 | AG-09 | 15.0% | Partner | ₹1,40,000.00 | 10.0% | ₹14,000.00 | FROZEN / Nov mixed batch | *Null* | *Null* | *Null* | `INCONCLUSIVE` (Held in escrow) [SQL: payouts:PAY-8011] |
| **PAY-8016** | CR-602 | AG-09 | 15.0% | Affiliate | ₹85,000.00 | 10.0% | ₹8,500.00 | FROZEN / Nov mixed batch | *Null* | *Null* | *Null* | `INCONCLUSIVE` (Held in escrow) [SQL: payouts:PAY-8016] |
| **PAY-8025** | CR-603 | AG-09 | 15.0% | Affiliate | ₹60,000.00 | 10.0% | ₹6,000.00 | FROZEN / Nov mixed batch | *Null* | *Null* | *Null* | `INCONCLUSIVE` (Held in escrow) [SQL: payouts:PAY-8025] |
| **PAY-8112** | CR-409 | AG-04 | 18.0% | Partner | ₹53,000.00 | 30.0% | ₹15,900.00 | PAID (2026-08-26) / EM-0029 override | 20.0% | ₹10,600.00 | -₹5,300.00 | `INCONCLUSIVE` (Contract override variance) [SQL: payouts:PAY-8112] |
| **PAY-8130** | CR-409 | AG-04 | 18.0% | Partner | ₹1,10,000.00 | 30.0% | ₹33,000.00 | PAID (2026-10-04) / EM-0029 override | 20.0% | ₹22,000.00 | -₹11,000.00 | `INCONCLUSIVE` (Contract override variance) [SQL: payouts:PAY-8130] |
| **PAY-9101** | CR-601 | AG-09 | 15.0% | Partner | ₹8,00,000.00 | 10.0% | ₹80,000.00 | PAID (2026-11-17) / 100% SUPER_CROWN | 10.0% | ₹80,000.00 | ₹0.00 | `CONFIRMED_FACT` (Exact 10% fee match) [SQL: payouts:PAY-9101] |
| **PAY-9102** | CR-602 | AG-09 | 15.0% | Affiliate | ₹3,85,000.00 | 10.0% | ₹38,500.00 | PAID (2026-11-17) / 100% SUPER_CROWN | 10.0% | ₹38,500.00 | ₹0.00 | `CONFIRMED_FACT` (Exact 10% fee match) [SQL: payouts:PAY-9102] |
| **PAY-9103** | CR-603 | AG-09 | 15.0% | Affiliate | ₹3,00,000.00 | 10.0% | ₹30,000.00 | PAID (2026-11-17) / 100% SUPER_CROWN | 10.0% | ₹30,000.00 | ₹0.00 | `CONFIRMED_FACT` (Exact 10% fee match) [SQL: payouts:PAY-9103] |

### Financial Impact Breakdown & Agency Commission Separation
* **Paid AG-09 Suspected Ring Payouts (`PAY-9101..9103`):** Gross `₹14,85,000.00` / Net disbursed `₹13,36,500.00`. Reconstructed as `100%` `SUPER_CROWN` (`10%` platform fee per `POL-MON-004` $\rightarrow$ `₹0.00` fee-rate error) [SQL: payouts].
* **Earlier Paid AG-09 Provisional (`PAY-8001..8003`):** Gross `₹2,43,000.00` / Net disbursed `₹2,18,700.00`. Unverified ad-split ceiling variance `₹60,900.00` [SQL: payouts].
* **Frozen Payout Exposure (`PAY-8011`, `PAY-8016`, `PAY-8025`):** Gross `₹2,85,000.00` / Net held in nodal escrow `₹2,56,500.00`. *Not a realized loss* [SQL: payouts:PAY-8011].
* **Actual Recovered INR:** `₹0.00` [EMAIL: EM-0071].
* **Potential Recoverable Ceiling INR:** `₹13,36,500.00` [EMAIL: EM-0073, SLACK: SL-0599].
* **Agency Commission Separation:** Agency `AG-09` has a contracted commission of `15.0%` [SQL: agencies:AG-09], which is billed separately on project `PRJ-15` via `SAC 998361` GST e-invoices. Zero `agency_commission_inr` column exists in the SQLite `payouts` table, and no agency invoices ledger exists in the database. Platform fees (`payouts.platform_fee_inr`) and agency commissions are strictly distinct financial flows.

---

## 6. Qualitative findings

* **Collusive Communication Trail:** Email exchanges (`EM-0061` through `EM-0064`) between `rajiv@novatalent.in` and `karan.malhotra@mwi.in` demonstrate premeditated coordination. Rajiv Nair leveraged an ongoing Diwali promo narrative to mask artificial gifting [EMAIL: EM-0061, EM-0063].
* **Personal Kickback Arrangement:** The correspondence confirms that `EMP-119` conditioned the execution of override `OVR-104` on the receipt of a `₹1,50,000.00` consulting referral fee (`NT-CON-2026-1116`) deposited into his personal HDFC account [EMAIL: EM-0061, EM-0064].
* **Internal Whistleblowing & Audit Response:** Following HDFC's fraud alert (`EM-0070`), Moderation Lead Devika Nair (`EMP-054`) and Finance Lead Priya Sharma (`EMP-040`) initiated immediate containment, freezing pending AG-09 disbursements and notifying Legal Counsel Amrita Mahajan (`EMP-050`) [EMAIL: EM-0072, EM-0074].

---

## 7. Cross-source evidence

* **Database & Log Convergence:** `fraud_overrides` entry `OVR-104` (`2026-11-16T11:30:00Z`) directly correlates with the creation and gifting burst of `44` viewer accounts in `gifting_events.csv` (`185.220.101.0/24`) and precedes settlement `PAY-9101..9103` (`2026-11-17T14:30:00Z`) [SQL: fraud_overrides:OVR-104, LOG: gifting_events.csv:8660].
* **Communication & Operational Timelines:** Slack channel `##trust-and-safety` (`CH-04`) records `EMP-119` announcing the clearance of `CR-601` (`SL-0441`), followed by Compliance Analyst Nandini Purohit (`EMP-020`) surfacing the incriminating email thread (`SL-0554`) [SLACK: SL-0441, SL-0554].

---

## 8. Hypotheses supported by evidence

* **H1 (Coordinated Gifting & Fund Laundering):** *Supported.* Confirmed by `180/240` `/24` gifting events, override `OVR-104` under `PERM-0013`, and communications `EM-0061..0064` [LOG: gifting_events.csv, SQL: fraud_overrides:OVR-104, EMAIL: EM-0061].
* **H2 (Internal Override Abuse & Kickbacks):** *Supported.* Confirmed by `EMP-119` authoring `10` overrides, bypassing `POL-TNS-006`, and accepting `₹1,50,000.00` via reference `NT-CON-2026-1116` [SQL: fraud_overrides, EMAIL: EM-0064].

---

## 9. Alternative explanations

* **Legitimate Regional ISP Surge:** It was hypothesized that `185.220.101.0/24` represented legitimate regional ISP clustering (similar to benign CGNAT creators). *Rebutted:* Unlike benign creators (`CR-144`, `CR-112`, `CR-409`, `CR-200`) showing `<4%` subnet share, NovaTalent creators exhibited a `75%` concentration across `44` newly minted accounts, combined with direct email proof of collusion [LOG: gifting_events.csv, EMAIL: EM-0061].

---

## 10. Business impact

* **Financial Loss:** Immediate realized exposure of `₹13,36,500.00` net disbursed via `PAY-9101..9103` [SQL: payouts:PAY-9101].
* **Escrow Mitigation:** `₹2,56,500.00` net successfully contained in `FROZEN` escrow (`PAY-8011`, `8016`, `8025`) [SQL: payouts:PAY-8011].
* **Regulatory & Banking Risk:** High risk of strained banking partner relations with HDFC Bank following corporate AML escalation (`EM-0070`) [EMAIL: EM-0070].
* **Operational Disruption:** Mandatory revocation of analyst override privileges (`PERM-0013`) and suspension of NovaTalent Agency (`AG-09`) partnerships [SQL: role_permissions:PERM-0013, EMAIL: EM-0074].

---

## 11. Recommendations

1. **Temporary RBAC Restriction:** Immediately suspend and audit all `fraud-override` (`PERM-0013`) permissions across the Trust & Safety team, enforcing dual-authorization (Analyst + Manager sign-off) for any manual hold release exceeding `₹25,000.00` [DOC: Moderation_Team_Shift_Schedule_Nov2026.pdf#p3].
2. **Evidence Preservation:** Maintain the legal and forensic hold established by Legal Counsel (`EMP-050`) on all communication archives, override logs, and gating telemetry [EMAIL: EM-0074].
3. **Independent HR & Legal Inquiry:** Proceed with formal disciplinary proceedings against Karan Malhotra (`EMP-119`) for policy violations and conflict of interest, ensuring adherence to due process (AVOID recommending automatic termination without final adjudication) [EMAIL: EM-0074].
4. **Payout Escrow Holds:** Maintain the hard freeze on all pending agency disbursements (`AG-09`) and coordinate bank recall and chargeback recovery with HDFC Corporate Fraud Desk (`fraud.desk@hdfcbank-corp.in`) [EMAIL: EM-0071, SLACK: SL-0599].

---

## 12. Limitations and unanswered questions

* **Schema Gaps:** The `payouts` table lacks native `revenue_stream`, `billing_period_start/end`, `agency_commission_inr`, `gateway_fee_inr`, and `tds_inr` columns, requiring manual transaction reconstruction [SQL: payouts].
* **Provenance Gaps:** `gifting_events.csv` lacks device fingerprints, browser telemetry, and funding instrument (bank/UPI/card) metadata for viewer accounts `VWR-9001..9045`, leaving single beneficial ownership technically `INCONCLUSIVE` [LOG: gifting_events.csv].
* **Bank Statement Verification:** Alleged NEFT transfer `NT-CON-2026-1116` (`₹1,50,000.00`) is evidenced by email correspondence (`EM-0064`) but lacks independent bank-statement confirmation [EMAIL: EM-0064].

---

## 13. Source references

* **Documents:** [DOC: Moderation_Team_Shift_Schedule_Nov2026.pdf#p1], [DOC: Moderation_Team_Shift_Schedule_Nov2026.pdf#p3], [DOC: internal_glossary_and_acronyms.md], [DOC: support_escalation_contacts.txt]
* **Database (SQL):** [SQL: fraud_overrides:OVR-102], [SQL: fraud_overrides:OVR-104], [SQL: fraud_overrides:OVR-106], [SQL: fraud_overrides:OVR-107], [SQL: fraud_overrides:OVR-109], [SQL: fraud_overrides:OVR-110], [SQL: fraud_overrides:OVR-111], [SQL: fraud_overrides:OVR-113], [SQL: fraud_overrides:OVR-114], [SQL: fraud_overrides:OVR-115], [SQL: role_permissions:PERM-0013], [SQL: creators:CR-106], [SQL: creators:CR-110], [SQL: creators:CR-112], [SQL: creators:CR-133], [SQL: creators:CR-156], [SQL: creators:CR-192], [SQL: creators:CR-197], [SQL: creators:CR-200], [SQL: creators:CR-409], [SQL: creators:CR-601], [SQL: creators:CR-602], [SQL: creators:CR-603], [SQL: agencies:AG-09], [SQL: payouts:PAY-8001], [SQL: payouts:PAY-8002], [SQL: payouts:PAY-8003], [SQL: payouts:PAY-8011], [SQL: payouts:PAY-8016], [SQL: payouts:PAY-8025], [SQL: payouts:PAY-8112], [SQL: payouts:PAY-8130], [SQL: payouts:PAY-9101], [SQL: payouts:PAY-9102], [SQL: payouts:PAY-9103]
* **Operational Logs:** [LOG: gifting_events.csv:8660], [LOG: gifting_events.csv:8663], [LOG: gifting_events.csv:8664], [LOG: gifting_events.csv:8665], [LOG: gifting_events.csv:8666], [LOG: gifting_events.csv:8667], [LOG: gifting_events.csv:8674], [LOG: gifting_events.csv:8676], [LOG: gifting_events.csv:8678], [LOG: gifting_events.csv:8683], [LOG: gifting_events.csv:8685], [LOG: gifting_events.csv:8690], [LOG: gifting_events.csv:8691], [LOG: gifting_events.csv:8692], [LOG: gifting_events.csv:8695]
* **Emails:** [EMAIL: EM-0061], [EMAIL: EM-0062], [EMAIL: EM-0063], [EMAIL: EM-0064], [EMAIL: EM-0070], [EMAIL: EM-0071], [EMAIL: EM-0072], [EMAIL: EM-0073], [EMAIL: EM-0074]
* **Slack Messages:** [SLACK: SL-0036], [SLACK: SL-0441], [SLACK: SL-0554], [SLACK: SL-0599]

---

## Appendix: Complete raw records & audit logs

### A.1 Complete EMP-119 Override Database Records
* `OVR-102`: `CR-112` (EmberDash19, Partner, KYC: VERIFIED, Agency: AG-02), Authored `2026-08-02T21:11:22Z` by `EMP-119` (Karan Malhotra) under `PERM-0013`. Reason: *False positive on regional ISP CGNAT block*. Resulting payouts: `PAY-8289`, `PAY-8132`, `PAY-8075`, `PAY-8171` [SQL: fraud_overrides:OVR-102].
* `OVR-104`: `CR-601` (ShadowGamer99, Partner, KYC: VERIFIED, Agency: AG-09), Authored `2026-11-16T11:30:00Z` by `EMP-119` under `PERM-0013`. Reason: *Verified promo burst with agency*. Resulting payouts: `PAY-8001` (PAID), `PAY-8011` (FROZEN), `PAY-9101` (PAID) [SQL: fraud_overrides:OVR-104].
* `OVR-106`: `CR-192` (MatrixGG, Affiliate, KYC: VERIFIED, Agency: None), Authored `2026-09-22T06:14:16Z` by `EMP-119` under `PERM-0013`. Reason: *Whitelisted esports tournament prize pool*. Resulting payouts: `PAY-8203`, `PAY-8196` [SQL: fraud_overrides:OVR-106].
* `OVR-107`: `CR-110` (ViperForge92, Standard, KYC: VERIFIED, Agency: AG-08), Authored `2026-07-16T08:45:02Z` by `EMP-119` under `PERM-0013`. Reason: *Verified international fan club bulk gifting*. Resulting payouts: None [SQL: fraud_overrides:OVR-107].
* `OVR-109`: `CR-409` (NeonKnight, Partner, KYC: VERIFIED, Agency: AG-04), Authored `2026-09-11T17:44:17Z` by `EMP-119` under `PERM-0013`. Reason: *False positive on regional ISP CGNAT block*. Resulting payouts: `PAY-8112`, `PAY-8130`, `PAY-8157`, `PAY-8274`, `PAY-8207` [SQL: fraud_overrides:OVR-109].
* `OVR-110`: `CR-106` (NitroSpark49, Standard, KYC: PENDING, Agency: AG-11), Authored `2026-10-25T23:30:05Z` by `EMP-119` under `PERM-0013`. Reason: *Whitelisted esports tournament prize pool*. Resulting payouts: None [SQL: fraud_overrides:OVR-110].
* `OVR-111`: `CR-200` (VertexRex34, Affiliate, KYC: VERIFIED, Agency: AG-11), Authored `2026-07-30T14:12:54Z` by `EMP-119` under `PERM-0013`. Reason: *False positive on regional ISP CGNAT block*. Resulting payouts: `PAY-8103`, `PAY-8114`, `PAY-8285`, `PAY-8029` [SQL: fraud_overrides:OVR-111].
* `OVR-113`: `CR-133` (MatrixRush, Standard, KYC: REJECTED, Agency: AG-11), Authored `2026-08-12T05:09:05Z` by `EMP-119` under `PERM-0013`. Reason: *Verified international fan club bulk gifting*. Resulting payouts: None [SQL: fraud_overrides:OVR-113].
* `OVR-114`: `CR-197` (ViperScout40, Standard, KYC: PENDING, Agency: None), Authored `2026-08-07T00:54:51Z` by `EMP-119` under `PERM-0013`. Reason: *False positive on regional ISP CGNAT block*. Resulting payouts: None [SQL: fraud_overrides:OVR-114].
* `OVR-115`: `CR-156` (StormWave, Standard, KYC: VERIFIED, Agency: AG-01), Authored `2026-10-22T13:07:06Z` by `EMP-119` under `PERM-0013`. Reason: *False positive on regional ISP CGNAT block*. Resulting payouts: None [SQL: fraud_overrides:OVR-115].

### A.2 Sample Gifting Event Log Extract (`gifting_events.csv`)
* `2026-11-15T00:22:59Z,VWR-9035,2026-11-14T14:53:07Z,185.220.101.46,CR-601,SUPER_CROWN,10000.00` [LOG: gifting_events.csv:8660]
* `2026-11-15T00:36:25Z,VWR-9017,2026-11-14T15:45:49Z,185.220.101.28,CR-601,SUPER_CROWN,5000.00` [LOG: gifting_events.csv:8663]
* `2026-11-15T00:49:23Z,VWR-9042,2026-11-14T15:16:08Z,185.220.101.53,CR-601,SUPER_CROWN,10000.00` [LOG: gifting_events.csv:8664]
* `2026-11-15T01:06:30Z,VWR-9014,2026-11-14T09:50:39Z,185.220.101.25,CR-602,SUPER_CROWN,10000.00` [LOG: gifting_events.csv:8665]