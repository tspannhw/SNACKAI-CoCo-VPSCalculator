# SNACKAI-CoCo-VPSCalculator
An unsupported informal VPS calculator.   This is for getting an idea.   Still validating.




# Private Sharing: Business Critical → VPS (Same Region)

## Architecture, SSA Behavior, TSS/CMK, Cost Analysis, and Replication Latency

---

## Table of Contents

1. [Executive Summary](#executive-summary)
2. [Architecture Overview](#architecture-overview)
3. [Will an SSA Be Created?](#will-an-ssa-be-created)
4. [TSS / CMK for SSA Accounts](#tss--cmk-for-ssa-accounts)
5. [Cost Analysis](#cost-analysis)
6. [Replication Latency](#replication-latency)
7. [Cost as % of Load/Merge Compute](#cost-as--of-loadmerge-compute)
8. [Decision Matrix](#decision-matrix)
9. [Operational Runbook](#operational-runbook)
10. [References](#references)

---

## Executive Summary

When a **Business Critical** (BC) provider shares native tables to a **Virtual Private Snowflake** (VPS) consumer — even in the **same region** — Snowflake creates a dedicated **Secure Share Area (SSA)** account. This is fundamentally different from BC-to-BC same-region sharing, which uses zero-copy direct shares with no data movement.

The VPS isolation requirement means:

- Data **is replicated** to a VPS-specific SSA
- You **will** incur replication compute, storage, and (potentially) transfer costs
- TSS/CMK **can and should** be enabled on the SSA (supported since Feb 2026)
- The replication adds latency vs. zero-copy sharing

For an 80M row × 2,500 column table, expect:

| Metric | Estimate |
|--------|----------|
| Compressed size | ~2.3 TB (at 4x compression) |
| Initial sync | 1–5 hours |
| Incremental refresh | 1–15 minutes per cycle |
| Monthly replication cost | Varies by change rate; see calculator |
| Replication as % of ETL | Typically 5–25% of load/merge compute |

---

## Architecture Overview

```
┌─────────────────────────────────────────────────────────┐
│                    SAME REGION                          │
│                                                         │
│  ┌──────────────────┐    Replication   ┌─────────────┐  │
│  │  BC Provider     │ ───────────────► │  SSA        │  │
│  │  Account         │    (auto-        │  (Dedicated │  │
│  │                  │     fulfillment) │   for VPS)  │  │
│  │  ┌─────────────┐ │                  │             │  │
│  │  │ Source DB   │ │                  │  ┌────────┐ │  │
│  │  │ 80M x 2500  │ │                  │  │Replica │ │  │
│  │  │ table       │ │                  │  │DB      │ │  │
│  │  └─────────────┘ │                  │  └────┬───┘ │  │
│  │                  │                  │       │     │  │
│  │  [TSS/CMK]       │                  │ [TSS/ │CMK] │  │
│  └──────────────────┘                  │       │     │  │
│                                        └───────┼─────┘  │
│                                                │        │
│                                   Secure Share │        │
│                                                │        │
│                                         ┌──────▼─────┐  │
│                                         │ VPS        │  │
│                                         │ Consumer   │  │
│                                         │ Account    │  │
│                                         │            │  │
│                                         │ [Isolated  │  │
│                                         │  infra]    │  │
│                                         └────────────┘  │
└─────────────────────────────────────────────────────────┘
```

### Key Components

| Component        | Description                                                                                             |
|------------------|---------------------------------------------------------------------------------------------------------|
| **BC Provider**  | Your Business Critical account that owns the source data                                                |
| **SSA**          | Snowflake-managed Secure Share Area — a separate account created automatically for VPS auto-fulfillment |
| **VPS Consumer** | The Virtual Private Snowflake account that consumes the shared data                                     |
| **Listing**      | A private listing created in Snowsight to share data with the VPS consumer                              |

---

## Will an SSA Be Created?

### Short Answer: **Yes.**

### Why?

VPS accounts operate in a **completely separate Snowflake environment**, isolated from all other Snowflake accounts. VPS accounts do not share any hardware resources with non-VPS accounts. This isolation is the core value proposition of VPS.

Because of this isolation:

1. **Direct shares do not cross the VPS boundary.** Even in the same region, a BC account and a VPS account are in different deployment environments.

2. **Auto-fulfillment is required.** When you create a private listing targeting a VPS consumer, Snowflake automatically detects the VPS deployment and provisions a **dedicated SSA** for that deployment.

3. **One SSA per VPS deployment per region.** The SSA is shared across all listings from your organization to that VPS deployment in that region.

From the [Snowflake documentation](https://docs.snowflake.com/en/collaboration/provider-listings-auto-fulfillment):

> *"For deployments such as Virtual Private Snowflake (VPS) and government-specific Snowflake environments, there is a separate secure share area (SSA) for each deployment. This ensures that auto-fulfillment remains compliant with strict security and data isolation requirements unique to those environments."*

### SSA Account Naming

SSA accounts follow a standard naming pattern:

```
AUTO_FULFILLMENT_AREA$PUBLIC_<CLOUD>_<REGION>
```

To discover your SSA accounts:

```sql
USE ROLE ORGADMIN;
SHOW GLOBAL ACCOUNTS LIKE '%AUTO_FULFILLMENT_AREA%' IN ORGANIZATION;
```

### Contrast with BC-to-BC Same Region

| Scenario | SSA Created? | Data Movement? | Latency               |
|-------------------------|----------------|-----------------------|---------------|
| BC → BC (same region)   | No             | No (zero-copy)        | Zero          |
| BC → VPS (same region)  | **Yes**        | **Yes** (replication) | Minutes–hours |
| BC → BC (cross region)  | Yes            | Yes                   | Minutes–hours |
| BC → VPS (cross region) | Yes            | Yes                   | Minutes–hours |

---

## TSS / CMK for SSA Accounts

### Can You Enable TSS/CMK on the SSA?

**Yes.** As of February 2026 (Snowflake release 10.5), Tri-Secret Secure is supported for SSA accounts.

### Why You Should Enable It

Since the SSA contains a replica of your data, it should have the same encryption posture as your primary account. Without TSS on the SSA:

- Your data in the SSA is protected only by Snowflake-managed keys
- You lose the "kill switch" capability — the ability to revoke your CMK and render data unreadable
- Audit/compliance gaps if your primary account requires TSS

### How to Enable TSS on SSA

**Prerequisites:**
- You must have a CMK already registered on your primary account
- You need the ORGADMIN role

**Steps:**

```sql
-- 1. List your SSA accounts
USE ROLE ORGADMIN;
SHOW GLOBAL ACCOUNTS LIKE '%AUTO_FULFILLMENT_AREA%' IN ORGANIZATION;

-- 2. Get CMK info for the SSA account
SELECT SYSTEM$GET_CMK_INFO('<SSA_ACCOUNT_NAME>');

-- 3. Generate cloud provider configuration
SELECT SYSTEM$GET_CMK_CONFIG('<SSA_ACCOUNT_NAME>');
-- For Azure: SELECT SYSTEM$GET_CMK_CONFIG('<SSA_ACCOUNT_NAME>', '<tenant_id>');

-- 4. Apply the KMS policy on your cloud provider (AWS KMS / Azure Key Vault / GCP KMS)
--    Use the output from step 3

-- 5. Verify connectivity
SELECT SYSTEM$VERIFY_CMK_INFO('<SSA_ACCOUNT_NAME>');

-- 6. Activate TSS
SELECT SYSTEM$ACTIVATE_CMK_INFO('<SSA_ACCOUNT_NAME>');
-- Rekeying takes up to 24 hours. Do NOT revoke old CMK until email confirmation.
```

### Cost Implications of TSS/CMK

| Cost Component | Source | Estimate |
|----------------|--------|----------|
| KMS API calls (Decrypt, GenerateDataKeyWithoutPlaintext) | Cloud provider bill | ~$0.03 per 10,000 requests |
| Additional rekeying compute | Snowflake (one-time during activation) | Minimal; included in platform |
| Key rotation overhead | Snowflake AMK rotation every 30 days | Transparent; no extra charge |
| Periodic data rekeying (if enabled) | Snowflake serverless | Credits at 2x multiplier |

**Typical monthly KMS cost for SSA:** $0.50–$5.00 (negligible relative to replication costs).

---

## Cost Analysis

### Cost Components

Replication to the SSA incurs four categories of cost:

#### 1. Compute (Replication Credits)

Snowflake's serverless replication engine runs at a **2x compute credit multiplier** plus **0.35x cloud services multiplier**.

The compute cost depends on:
- Volume of data replicated (initial full copy + ongoing changes)
- Number of micro-partitions affected
- Refresh frequency

#### 2. Data Transfer

| Scenario                  | Cost per TB   |
|---------------------------|---------------|
| Same region, same cloud   | **$0** (free) |
| Cross-region, same cloud  | ~$20/TB       |
| Cross-cloud               | ~$90–120/TB.  |

**For your scenario (same region): $0 transfer cost.**

#### 3. SSA Storage

The SSA stores a full replica of the shared data:
- On-demand: ~$40/TB/month
- Capacity pricing: ~$23/TB/month

#### 4. TSS/CMK (KMS API Costs)

Cloud provider KMS charges for encrypt/decrypt operations. Typically negligible ($0.50–$5/month).

### Sizing Your Table: 80M Rows × 2,500 Columns

| Parameter                     | Value                     |
|-------------------------------|---------------------------|
| Rows                          | 80,000,000                |
| Columns                       | 2,500                     |
| Avg bytes/cell (uncompressed) | 50 bytes (conservative)   |
| Uncompressed size             | ~9.3 TB                   |
| Compression ratio             | 3x–5x (Snowflake typical) |
| **Compressed size**           | **~1.9–3.1 TB**           |
| Mid-estimate compressed       | **~2.3 TB**               |

> **Note:** 2,500 columns is extremely wide. Snowflake stores data in columnar micro-partitions (~16 MB compressed each). Wide tables produce more micro-partitions per row, which increases replication overhead per row changed.

### Cost Estimate: Same-Region BC → VPS

Using the included calculator with default assumptions:

| Component           | Initial (One-Time) | Monthly (Ongoing)  |
|---------------------|--------------------|--------------------|
| Replication compute | ~$100–400          | ~$200–1,500.       |
| Cloud services      | (included above)   | (included above)   |
| Data transfer       | $0                 | $0                 |
| SSA storage         | —                  | ~$53–92            |
| TSS/CMK (KMS).      | —                  | ~$1–5              |
| **Total**           | **~$100–400**      | **~$250–1,600**    |

> These are rough estimates. Actual costs depend heavily on: change rate, micro-partition distribution, warehouse sizing, and your contracted credit rate. Use the included Streamlit calculator for precise modeling.

### Credit Rate Impact

| Edition               | Credit Rate (list) | 10 credits/day cost |
|-----------------------|--------------------|---------------------|
| Standard              | $2.00–3.10.        | $20–31/day          |
| Enterprise            | $3.00–4.65         | $30–47/day          |
| **Business Critical** | **$4.00–6.20**     | **$40–62/day**      |
| VPS                   | $6.00–9.30         | $60–93/day          |

> The replication compute is billed to the **provider** (BC account) at **BC rates**, not VPS rates. The SSA is managed by Snowflake and costs are attributed to the provider's organization.

---

## Replication Latency

### Initial Sync

The first auto-fulfillment transfers the entire database (or selected objects in SUB_DATABASE mode) to the SSA.

| Compressed Size     | Estimated Initial Sync |
|---------------------|------------------------|
| 1 TB                | 0.5–2 hours            |
| 2.3 TB (your table) | **1–5 hours**          |
| 5 TB                | 2.5–10 hours           |
| 10 TB               | 5–20 hours             |

Factors affecting initial sync:
- Snowflake's internal replication throughput (~0.5–2 TB/hour)
- Micro-partition count (more partitions = more metadata overhead)
- Concurrent replication jobs in the SSA
- Database size limit: 10 TB default (can be increased via support)

### Incremental Refresh

After initial sync, only changed micro-partitions are replicated.

| Daily Change Rate | Change Volume (2.3 TB table) | Per-Refresh Latency (hourly) |
|-------------------|------------------------------|------------------------------|
| 1%                | ~23 GB                       | 1–3 minutes                  |
| 5%                | ~115 GB                      | 2–8 minutes                  |
| 10%               | ~230 GB                      | 5–15 minutes                 |
| 25%               | ~575 GB                      | 10–30 minutes                |

> **Wide table penalty:** With 2,500 columns, even a single-column update to a row rewrites the entire micro-partition containing that row. If updates are spread across many partitions, the effective replication volume can exceed the naive change-rate estimate.

### Configuring Refresh Frequency

```
Minimum: 10 minutes (for listings)
Recommended for your table: 30–60 minutes
Maximum: 24 hours
```

More frequent refreshes = lower latency but higher compute cost.

---

## Cost as % of Load/Merge Compute

A useful way to think about replication cost:

> **"How much does sharing cost relative to the compute I already spend loading and transforming this data?"**

### Formula

```
Replication % = (Daily Replication Credits / Daily ETL Credits) × 100
```

### Typical Ranges

| Change Pattern           | Refresh Freq | Replication as % of ETL |
|--------------------------|--------------|-------------------------|
| Low churn (1% daily)     | Hourly       | 2–8%                    |
| Medium churn (5% daily)  | Hourly       | 5–20%                   |
| High churn (10% daily)   | Hourly       | 10–35%                  |
| Bulk reload (100% daily) | Daily        | 30–80%                  |

### Example for Your Table

Assuming:
- 5% daily change rate
- 60-minute refresh interval
- 100 credits/day ETL budget
- BC credit rate of $4.50

**Estimated replication cost: ~10–20% of your daily ETL compute.**

This is a reasonable overhead for the security and isolation benefits of VPS sharing.

---

## Decision Matrix

| Criterion                | Direct Share (BC→BC) | Private Listing + Auto-Fulfillment (BC→VPS) | Manual Replication |
|--------------------------|---------------------|---------------------------------------------|-------------------|
| VPS consumer support     | No      | **Yes** | Yes (complex) |
| SSA created              | No      | Yes (automatic) | No (you manage accounts) |
| Data movement            | None    | Automatic | Manual |
| TSS/CMK on replica.      | N/A     | Yes (since Feb 2026) | Yes (your account) |
| Latency                  | Zero    | Minutes | Minutes (you control) |
| Cost                     | Zero    | Replication + storage | Replication + storage + management |
| Operational burden       | Minimal | Low (Snowflake manages SSA) | **High** |
| Refresh control          | Instant | Configurable interval | Full control |

**Recommendation:** Use **Private Listing + Auto-Fulfillment** for BC→VPS sharing. It is the supported, lowest-operational-burden path. Manual replication gives more control but requires managing accounts, replication groups, and shares yourself.

---

## Operational Runbook

### Setup Checklist

- [ ] Create private listing in Snowsight (Provider Studio)
- [ ] Configure auto-fulfillment refresh interval (recommend 60 min for 2.3 TB)
- [ ] Use SUB_DATABASE mode (default; only replicate shared objects)
- [ ] Verify SSA account creation: `SHOW GLOBAL ACCOUNTS LIKE '%AUTO_FULFILLMENT_AREA%'`
- [ ] Register CMK for SSA (if TSS required)
- [ ] Activate TSS on SSA account
- [ ] Verify TSS activation: `SYSTEM$GET_CMK_INFO('<SSA_ACCOUNT>')`
- [ ] Consumer installs listing and creates database from share

### Monitoring

```sql
-- Replication usage history (provider account)
SELECT *
FROM SNOWFLAKE.ACCOUNT_USAGE.REPLICATION_USAGE_HISTORY
WHERE START_TIME > DATEADD('day', -7, CURRENT_TIMESTAMP())
ORDER BY START_TIME DESC;

-- Listing auto-fulfillment refresh history
SELECT *
FROM SNOWFLAKE.ACCOUNT_USAGE.LISTING_AUTO_FULFILLMENT_REFRESH_DAILY
WHERE DATE > DATEADD('day', -7, CURRENT_DATE());

-- Storage in SSA
SELECT *
FROM SNOWFLAKE.ACCOUNT_USAGE.LISTING_AUTO_FULFILLMENT_DATABASE_STORAGE_DAILY
WHERE DATE > DATEADD('day', -7, CURRENT_DATE());
```

### Cost Monitoring

Use the included Streamlit dashboard or CLI calculator:

```bash
# Quick estimate
python cost_calculator.py --rows 80000000 --columns 2500

# With custom parameters
python cost_calculator.py \
  --rows 80000000 \
  --columns 2500 \
  --avg-bytes 50 \
  --compression 4.0 \
  --change-rate 5 \
  --refresh-minutes 60 \
  --credit-rate 4.50 \
  --load-credits 100
```

---

## References

- [Auto-fulfillment for listings](https://docs.snowflake.com/en/collaboration/provider-listings-auto-fulfillment)
- [Auto-fulfillment costs](https://other-docs.snowflake.com/en/collaboration/provider-understand-cost-auto-fulfillment)
- [Tri-Secret Secure with SSA accounts](https://docs.snowflake.com/en/user-guide/security-encryption-tss-ssa)
- [TSS Self-Service](https://docs.snowflake.com/en/user-guide/security-encryption-tss-self-serve)
- [Snowflake editions](https://docs.snowflake.com/en/user-guide/intro-editions)
- [Override share restrictions (BC→non-BC)](https://docs.snowflake.com/en/user-guide/override_share_restrictions)
- [Share data across regions](https://docs.snowflake.com/en/user-guide/secure-data-sharing-across-regions-platforms)
- [Replication feature matrix](https://docs.snowflake.com/en/user-guide/account-replication-intro)
- [Egress Cost Optimizer](https://docs.snowflake.com/en/collaboration/provider-listings-auto-fulfillment-eco-configure)
- [Snowflake Service Consumption Table](https://www.snowflake.com/legal-files/CreditConsumptionTable.pdf)
