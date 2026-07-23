# User Flow
## QRG Cron System

| Field | Value |
|-------|-------|
| Document Version | 1.0 |
| Date | 2026-07-20 |
| Status | Draft for Review |

---

## 1. Flow 1 — Admin Configures a Job

**Actor:** QRG Analyst / Database Administrator

```
Admin opens DB management tool (e.g., DBeaver, psql)
  │
  ├─► INSERT or UPDATE a row in aims_meta.qrg_job_configs
  │     ├─ job_name        = "QRG_CRON_001"
  │     ├─ job_type        = "scheduled"
  │     ├─ cron_expression = "5 * * * *"   (every hour at :05)
  │     ├─ enabled         = TRUE
  │     └─ config_context  = {
  │             "recipients":       ["user@domain.com"],
  │             "assignment_group": ["GBL-ELSP", "GBL-ELSP L2"],
  │             "statuses":         ["New", "Open", "In Progress"]
  │           }
  │
  └─► Notify Platform Team to restart the QRG Cron service
        │
        └─► Service restarts → reads DB → registers the job
              └─► Log: "Registered job QRG_CRON_001. Next run: 2026-07-20 05:05 UTC"
```

---

## 2. Flow 2 — System Startup

**Actor:** Platform Engineer / Deployment Pipeline

```
Service process starts (python main.py)
  │
  ├─► Load environment variables from .env
  ├─► Initialise logging
  ├─► Connect to PostgreSQL
  │     └─► [FAILURE] → Log error, exit process (no silent start)
  │
  ├─► Query: SELECT * FROM aims_meta.qrg_job_configs WHERE enabled = TRUE
  │
  ├─► For each enabled job row:
  │     ├─ Parse config_context JSON
  │     ├─ Validate fields (recipients, assignment_group, statuses)
  │     │     └─► [INVALID] → Log warning, skip job (do not crash)
  │     └─ Register with APScheduler (CronTrigger from cron_expression)
  │
  ├─► Log: "X jobs registered. Scheduler starting."
  └─► APScheduler blocking loop begins (service is now live)
```

---

## 3. Flow 3 — Scheduled Job Execution (Happy Path)

**Actor:** APScheduler (automated)

```
APScheduler fires job at scheduled time
  │
  ├─► Re-fetch latest config from DB for this job_id
  │
  ├─► Parse config_context:
  │     ├─ assignment_groups = ["GBL-ELSP", "GBL-ELSP L2"]
  │     ├─ statuses          = ["New", "Open", "In Progress"]
  │     └─ recipients        = ["user@domain.com"]
  │
  ├─► Compute pairs (Cartesian product):
  │     (GBL-ELSP     × New),  (GBL-ELSP     × Open),  (GBL-ELSP     × In Progress)
  │     (GBL-ELSP L2  × New),  (GBL-ELSP L2  × Open),  (GBL-ELSP L2  × In Progress)
  │     → 6 API calls total
  │
  ├─► For each pair (GBL-ELSP, New):
  │     ├─ Build payload: { assignment_group: "GBL-ELSP", state: "New", ... }
  │     ├─ POST to Quality Check API
  │     ├─ Receive JSON response (list of ticket records)
  │     └─ Append records to result set
  │
  ├─► (Repeat for remaining 5 pairs)
  │
  ├─► Merge all records into one in-memory CSV
  │     └─ Headers from API response keys
  │     └─ One row per ticket record
  │
  ├─► Send email:
  │     ├─ To:      user@domain.com
  │     ├─ Subject: "QRG Quality Report — QRG_CRON_001 — 2026-07-20 05:05 UTC"
  │     ├─ Body:    "Run complete. 87 records. 6/6 pairs succeeded."
  │     └─ Attach:  QRG_CRON_001_2026-07-20_0505.csv
  │
  ├─► Update DB:
  │     ├─ last_run_at = 2026-07-20 05:05:42 UTC
  │     └─ next_run_at = 2026-07-20 06:05:00 UTC
  │
  └─► Log: "Job QRG_CRON_001 complete. 87 records. 0 pairs failed."
```

---

## 4. Flow 4 — Scheduled Job Execution (Partial Failure Path)

**Actor:** APScheduler (automated)

```
APScheduler fires job
  │
  ├─► (Same config load and pair computation as Flow 3)
  │
  ├─► For each pair:
  │     ├─ (GBL-ELSP, New)          → SUCCESS → 34 records appended
  │     ├─ (GBL-ELSP, Open)         → FAILURE → HTTP 503 received
  │     │     └─► Log: "FAILED pair (GBL-ELSP, Open) — HTTP 503 Service Unavailable"
  │     │     └─► Skip this pair, continue
  │     ├─ (GBL-ELSP, In Progress)  → SUCCESS → 12 records appended
  │     ├─ (GBL-ELSP L2, New)       → SUCCESS → 19 records appended
  │     ├─ (GBL-ELSP L2, Open)      → SUCCESS → 8 records appended
  │     └─ (GBL-ELSP L2, In Progress) → SUCCESS → 14 records appended
  │
  ├─► Result set: 87 records (from 5 of 6 pairs)
  │
  ├─► Build CSV from 87 records
  │
  ├─► Send email:
  │     ├─ To:      user@domain.com
  │     ├─ Subject: "QRG Quality Report — QRG_CRON_001 — 2026-07-20 05:05 UTC"
  │     ├─ Body:    "Run complete. 87 records from 5/6 pairs.
  │     │            Skipped: (GBL-ELSP, Open) — HTTP 503."
  │     └─ Attach:  QRG_CRON_001_2026-07-20_0505.csv
  │
  └─► Update DB and log failure summary
```

---

## 5. Flow 5 — All API Calls Fail

**Actor:** APScheduler (automated)

```
APScheduler fires job
  │
  ├─► All (group, status) pairs → FAILURE (network outage / API down)
  │     └─► All failures logged individually
  │
  ├─► Result set: empty (0 records)
  │
  ├─► No CSV generated
  │
  ├─► Send notification email (no attachment):
  │     ├─ To:      user@domain.com
  │     ├─ Subject: "QRG Quality Report — QRG_CRON_001 — 2026-07-20 05:05 UTC [NO DATA]"
  │     └─ Body:    "All 6 API calls failed. No report generated.
  │                  Please check the Quality Check API and review logs."
  │
  └─► Update last_run_at; log: "Job QRG_CRON_001 — 0 records, 6 pairs failed."
```

---

## 6. Flow 6 — Recipient Consumes the Report

**Actor:** Assignment Group Owner

```
Recipient receives email in inbox
  │
  ├─► Opens email
  │     ├─ Subject: "QRG Quality Report — QRG_CRON_001 — 2026-07-20 05:05 UTC"
  │     └─ Body: summary of records and any skipped pairs
  │
  ├─► Downloads attachment: QRG_CRON_001_2026-07-20_0505.csv
  │
  ├─► Opens CSV in Excel / BI tool
  │     └─ Reviews ticket quality findings per row
  │
  └─► Takes action in ServiceNow on flagged tickets
```

---

## 7. Flow 7 — Disabling a Job

**Actor:** QRG Analyst / Database Administrator

```
Admin updates row in aims_meta.qrg_job_configs
  └─ SET enabled = FALSE WHERE job_name = 'QRG_CRON_001'

Admin notifies Platform Team to restart the service

Service restarts
  └─► Does NOT register QRG_CRON_001 (enabled = FALSE)
  └─► Job no longer fires
```
