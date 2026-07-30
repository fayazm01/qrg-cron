# User Flow
## QRG Cron System

| Field | Value |
|-------|-------|
| Document Version | 1.2 |
| Date | 2026-07-30 |
| Status | Updated — reflects delivered system |

### Revision History

| Version | Change |
|---------|--------|
| 1.0 | Initial draft |
| 1.1 | Flow 3/4/5/6 updated: API calls are per group (not Cartesian product), state filter applied post-call; attachment is `.xlsx` not `.csv`; email body includes quality stats; audit row written after each run |
| 1.2 | Flow 2: SMTP startup validation step added; Flow 3: API calls reverted to per-(group,state) pair with state in payload; post-call state filter step removed; enabled flag re-check at fire time noted; EMAIL_FAILED audit status added |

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
  ├─► Validate SMTP config (SMTP_HOST, SMTP_SENDER must be set)
  │     └─► [MISSING] → Log error, exit process (code 1)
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
  ├─► Check config.enabled — if False, log JOB_SKIPPED and return immediately
  │
  ├─► Parse config_context:
  │     ├─ assignment_groups = ["GBL-ELSP", "GBL-ELSP L2"]
  │     ├─ statuses          = ["New", "Open", "In Progress"]
  │     └─ recipients        = ["user@domain.com"]
  │
  ├─► Build pairs = Cartesian product (2 groups × 3 statuses = 6 API calls total)
  │
  ├─► For each (group, state) pair:
  │     ├─ POST { assignment_group: "GBL-ELSP", state: "New" } to Quality Check API
  │     ├─ Receive JSON response (tickets for that group+state)
  │     └─ Flatten and append records to result set
  │     ├─ POST { assignment_group: "GBL-ELSP", state: "Open" }  ... etc
  │     └─ (repeat for all 6 pairs)
  │
  ├─► Build three-sheet Excel report in memory
  │     ├─ Pivot sheet:   PASS/FAIL/NA counts by group and state
  │     ├─ Summary sheet: one row per ticket with grade, quality%, score
  │     └─ Details sheet: one row per check result
  │
  ├─► Send email:
  │     ├─ To:      user@domain.com
  │     ├─ Subject: "QRG Quality Report — QRG_CRON_001 — 2026-07-20 05:05 UTC"
  │     ├─ Body:    Groups: 2/2 fetched | Tickets: 52 | Passed: 38 | Pass Rate: 73%
  │     │           Avg Quality: 74.5% | Grades: A:5 B:12 C:20 D:10 F:5
  │     │           [per-group table] | See attachment for full details.
  │     └─ Attach:  QRG_CRON_001_2026-07-20_0505.xlsx
  │
  ├─► Update DB:
  │     ├─ last_run_at = 2026-07-20 05:05:42 UTC
  │     └─ next_run_at = 2026-07-20 06:05:00 UTC
  │
  ├─► Write audit row to qrg_cron_jobs (status=COMPLETED — all pairs ok, email sent)
  │
  └─► Log: "event=JOB_COMPLETE job_name=QRG_CRON_001 total_records=87 failed_pairs=0"
```

---

## 4. Flow 4 — Scheduled Job Execution (Partial Failure Path)

**Actor:** APScheduler (automated)

```
APScheduler fires job
  │
  ├─► (Same config load as Flow 3)
  │
  ├─► For each (group, state) pair (6 total):
  │     ├─ (GBL-ELSP, New)     → SUCCESS → records appended
  │     ├─ (GBL-ELSP L2, New)  → FAILURE → HTTP 503 received
  │     │     └─► Log: "event=API_FAILURE group=GBL-ELSP L2 state=New error=HTTP 503 ..."
  │     │     └─► Append (group, state, error) to failed_pairs; continue
  │     └─ (remaining pairs) → each processed independently
  │
  ├─► Build Excel report from available records
  │
  ├─► Send email:
  │     ├─ To:      user@domain.com
  │     ├─ Subject: "QRG Quality Report — QRG_CRON_001 — 2026-07-20 05:05 UTC [PARTIAL]"
  │     ├─ Body:    Groups: 1/2 fetched (1 failed) | Tickets: 34 | ...
  │     │           Groups not fetched: GBL-ELSP L2 — HTTP 503 Service Unavailable
  │     └─ Attach:  QRG_CRON_001_2026-07-20_0505.xlsx
  │
  ├─► Write audit row to qrg_cron_jobs (status=COMPLETED — ≥1 pair succeeded, email sent)
  │         [status=EMAIL_FAILED if email delivery failed]
  │
  └─► Update DB and log failure summary
```

---

## 5. Flow 5 — All API Calls Fail

**Actor:** APScheduler (automated)

```
APScheduler fires job
  │
  ├─► All groups → FAILURE (network outage / API down)
  │     └─► All failures logged individually
  │
  ├─► Result set: empty (0 records after filter)
  │
  ├─► No Excel report generated
  │
  ├─► Send notification email (no attachment):
  │     ├─ To:      user@domain.com
  │     ├─ Subject: "QRG Quality Report — QRG_CRON_001 — 2026-07-20 05:05 UTC [NO DATA]"
  │     └─ Body:    "All API calls failed — no report was generated.
  │                  Please check QC API availability and review the application logs."
  │
  ├─► Write audit row to qrg_cron_jobs (status=FAILED)
  │
  └─► Update last_run_at; log: "event=JOB_COMPLETE ... total_records=0 failed_groups=2"
```

---

## 6. Flow 6 — Recipient Consumes the Report

**Actor:** Assignment Group Owner

```
Recipient receives email in inbox
  │
  ├─► Opens email
  │     ├─ Subject: "QRG Quality Report — QRG_CRON_001 — 2026-07-20 05:05 UTC"
  │     └─ Body (HTML): tiles showing Tickets Reviewed / Passed / Failed / Pass Rate,
  │                     Avg Quality score, grade distribution pills (A–F),
  │                     per-group PASS/FAIL/Total/Avg Quality table,
  │                     and a link to the attached file for full details
  │
  ├─► Opens attachment: QRG_CRON_001_2026-07-20_0505.xlsx
  │     ├─ Pivot sheet opens by default
  │     │     └─ Click group/state label → jumps to matching rows in Details
  │     ├─ Summary sheet: one row per ticket with grade and quality score
  │     └─ Details sheet: one row per check result with fix hints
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

> **Note:** If a job is disabled in the DB between restarts without restarting the service, the registered APScheduler job will still fire at its scheduled time. However, `execute()` re-fetches the config from DB at fire time and performs an early exit if `config.enabled is False` — no report is generated and no email is sent.
```
