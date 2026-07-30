# System Design
## QRG Cron System

| Field | Value |
|-------|-------|
| Document Version | 1.4 |
| Date | 2026-07-30 |
| Status | Updated — reflects development decisions |

### Revision History

| Version | Change |
|---------|--------|
| 1.0 | Initial draft |
| 1.1 | Report Builder replaces CSV Builder; Excel (.xlsx) replaces CSV; API response structure confirmed (nested object); SSL verification disabled; openpyxl added to stack |
| 1.2 | Three-sheet Excel report (Pivot + Summary + Details) with hyperlink drill-down; run audit logging to `aims_meta.qrg_cron_jobs` after each execution; data flow and error handling tables updated |
| 1.3 | API fan-out changed to per-group calls with post-call state filter; request payload simplified; response shape updated with ticket_number/ticket_url/grading fields; NA check status added; Data Flow step 4 updated |
| 1.4 | Reverted to Cartesian product fan-out: each (group, state) pair generates one API call; state added to payload; post-call filter removed; `ApiCallError` introduced; default timeout corrected to 60s; `validate_config()` startup check; `EMAIL_FAILED` audit status; `constants.py` noted |

---

## 1. System Overview

The QRG Cron System is a single Python process that self-schedules using APScheduler, driven by job configurations stored in a PostgreSQL database. At each scheduled interval it calls an internal Quality Check API for every `(assignment_group, status)` pair defined in the job config, flattens and aggregates the results, delivers a three-sheet Excel report (Pivot + Summary + Details) via email, and writes an audit row to `aims_meta.qrg_cron_jobs`.

```
┌─────────────────────────────────────────────────────────────────────┐
│                        QRG Cron Service (Python Process)            │
│                                                                     │
│  ┌──────────────────┐   fires    ┌──────────────────────────────┐  │
│  │   APScheduler    │──────────► │        Job Executor          │  │
│  │  (CronTrigger)   │            │  (orchestrates one full run) │  │
│  └──────────────────┘            └───────────┬──────────────────┘  │
│           ▲                                  │                     │
│           │ register jobs on startup         │ calls               │
│           │                                  ▼                     │
│  ┌────────┴──────────┐            ┌──────────────────────────────┐  │
│  │  Scheduler Loader │            │       API Client             │  │
│  │  (reads DB)       │            │  (POST per group×status,     │  │
│  └───────────────────┘            │   flattens nested response)  │  │
│                                   └──────────────────────────────┘  │
│                                             │                      │
│                                             │ flat records         │
│                                             ▼                      │
│                                   ┌──────────────────────────────┐  │
│                                   │      Report Builder          │  │
│                                   │ (Pivot+Summary+Details+links)│  │
│                                   └──────────────────────────────┘  │
│                                             │                      │
│                                             │ xlsx bytes           │
│                                             ▼                      │
│                                   ┌──────────────────────────────┐  │
│                                   │       Email Sender           │  │
│                                   │  (SMTP with .xlsx attachment)│  │
│                                   └──────────────────────────────┘  │
│                                             │                      │
│                                             │ update timestamps    │
│                                             │ + log audit row      │
│                                             ▼                      │
│                                   ┌──────────────────────────────┐  │
│                                   │       DB Handler             │  │
│                                   │  (AIMSMetaDB / psycopg2)     │  │
│                                   └──────────────────────────────┘  │
└─────────────────────────────────────────────────────────────────────┘
          │                    │                       │
          ▼                    ▼                       ▼
   PostgreSQL DB        Quality Check API       SMTP Mail Server
   aims_meta            (Internal HTTP,         (Company relay)
   .qrg_job_configs      self-signed cert)
   .qrg_cron_jobs
```

---

## 2. Component Descriptions

| Component | Responsibility |
|-----------|----------------|
| **APScheduler** | In-process scheduler; fires registered jobs at their cron-defined time |
| **Scheduler Loader** | Reads all enabled jobs from DB at startup; registers each with APScheduler; logs next run time via `croniter` |
| **Job Executor** | Orchestrates a single run: reads config, fans out API calls, builds Excel report, sends email, updates DB |
| **API Client** | Constructs the payload, POSTs to the Quality Check API (SSL verification disabled), and flattens the nested response into a list of flat dicts |
| **Report Builder** | Accepts flat records; builds a three-sheet Excel workbook (Pivot + Summary + Details) in memory using `openpyxl`; Pivot label cells are hyperlinks to Details rows |
| **Email Sender** | Sends one email per run with the `.xlsx` report as an attachment via SMTP/STARTTLS |
| **DB Handler** | Manages PostgreSQL connections and all SQL interactions (`AIMSMetaDB` class) |

---

## 3. Data Flow

```
Step 1 — Startup
  DB (qrg_job_configs) ──► Scheduler Loader ──► APScheduler (register jobs)

Step 2 — At scheduled time
  APScheduler ──fires──► Job Executor

Step 3 — Config load
  Job Executor ──► DB Handler ──► DB (re-fetch latest config for job_id)

Step 4 — Fan-out API calls (per group)
  Job Executor ──► API Client ──POST {assignment_group}──► Quality Check API (HTTPS, no SSL verify)
  Quality Check API ──nested JSON object──► API Client ──flatten──► flat records list
  Job Executor ──post-filter by config.statuses──► filtered records list

Step 5 — Excel report generation
  Job Executor ──flat records──► Report Builder ──in-memory xlsx bytes──► Job Executor

Step 6 — Email delivery
  Job Executor ──► Email Sender ──SMTP/STARTTLS + .xlsx attachment──► Recipients

Step 7 — State update
  Job Executor ──► DB Handler ──UPDATE last_run_at, next_run_at──► DB (qrg_job_configs)

Step 8 — Run audit logging
  Job Executor ──► DB Handler ──INSERT one row──► DB (qrg_cron_jobs)
  Row contains: job_id, config_id, status, scheduled_at, started_at,
                completed_at, retry_count, payload (JSONB), error_message
```

---

## 4. Technology Stack

| Layer | Technology | Notes |
|-------|-----------|-------|
| Language | Python 3.x | |
| Scheduler | APScheduler | `BlockingScheduler` with `CronTrigger` |
| Next-run computation | `croniter` | Used at registration time; avoids APScheduler pre-start limitation |
| Database Driver | psycopg2 | `RealDictCursor` for dict-keyed row access |
| HTTP Client | `requests` | `verify=False` for internal self-signed cert; warnings suppressed |
| Report Generation | `openpyxl` + `io.BytesIO` | In-memory `.xlsx`; no disk writes |
| Email | `smtplib` + `email.message` | STARTTLS; MIME type `application/vnd.openxmlformats-officedocument.spreadsheetml.sheet` |
| Config / Secrets | `python-dotenv` | `.env` file |
| Logging | Python `logging` | Structured key=value output |

---

## 5. External Integrations

### 5.1 Quality Check API

| Property | Value |
|----------|-------|
| Type | Custom internal HTTP REST API |
| Method | `POST` |
| SSL | Self-signed certificate — `verify=False`, `InsecureRequestWarning` suppressed |
| Auth | None (internal network) |
| Timeout | 60 seconds per call (configurable via `QC_API_TIMEOUT`) |
| Error handling | All error paths raise `ApiCallError`; job executor catches and skips the pair: non-2xx, timeout, connection error, unexpected shape |

**Request payload per call:**
```json
{
  "assignment_group": "<group>",
  "state": "<state>"
}
```

> Each API call targets one specific `(assignment_group, state)` pair. The total call count equals `len(assignment_groups) × len(statuses)`. No post-call state filtering is needed.

**Response shape (confirmed):**
```json
{
  "total": 2,
  "success_count": 2,
  "failure_count": 0,
  "status": "Bulk evaluation completed successfully",
  "results": [
    {
      "ticket_number": "INC...",
      "ticket_url": "https://...",
      "assignment_group": "...",
      "state": "Open",
      "status": "Success",
      "summary": {
        "Passed": 1, "Failed": 9, "NA": 0,
        "Passed with warnings": 0, "Total": 10
      },
      "grading": {
        "Obtained Score": 10,
        "Maximum Score": 20,
        "Quality Percentage": 50.0,
        "Grade": "C",
        "Remarks": "Average"
      },
      "results": [
        {
          "identifier": "...",
          "check_name": "...",
          "status": "PASS | FAIL | NA",
          "message": "...",
          "is_mandatory": true,
          "details": { "fix": "...", "priority": "...", "created_on": "...", "resolved_at": "..." }
        }
      ]
    }
  ]
}
```

**Empty / no-tickets response:**
```json
{
  "total": 0, "success_count": 0, "failure_count": 0,
  "results": [],
  "status": "No tickets found for the specified assignment group and date range."
}
```
Empty results are returned as an empty list — the job executor handles this as a no-data run.

---

### 5.2 PostgreSQL Database

| Property | Value |
|----------|-------|
| Schema | `aims_meta` |
| Tables | `qrg_job_configs` (job configuration), `qrg_cron_jobs` (run audit log) |
| Driver | psycopg2 with `RealDictCursor` |
| Connection | Short-lived per operation via context manager in `AIMSMetaDB` |

---

### 5.3 SMTP Mail Server

| Property | Value |
|----------|-------|
| Protocol | SMTP with STARTTLS |
| Port | 587 (configurable via `SMTP_PORT` env var) |
| Credentials | `SMTP_HOST`, `SMTP_PORT`, `SMTP_SENDER` from `.env` |

---

## 6. Environment Variables

| Variable | Purpose |
|----------|---------|
| `DB_HOST` | PostgreSQL host |
| `DB_PORT` | PostgreSQL port |
| `DB_DATABASE` | Database name |
| `DB_USER` | DB username |
| `DB_PASSWORD` | DB password |
| `DB_OPTIONS` | DB connection options |
| `SMTP_HOST` | SMTP relay hostname |
| `SMTP_PORT` | SMTP port (default: 587) |
| `SMTP_SENDER` | From address for all emails |
| `QC_API_BASE_URL` | Base URL of the Quality Check API |
| `QC_API_TIMEOUT` | HTTP request timeout in seconds (default: 60) |

---

## 7. Deployment Topology

```
┌──────────────────────────────────────┐
│  Host / Container                    │
│                                      │
│  ┌────────────────────────────────┐  │
│  │  python main.py                │  │
│  │  (QRG Cron Service)            │  │
│  │  - runs as a long-lived process│  │
│  │  - single process, no workers  │  │
│  └────────────────────────────────┘  │
│                                      │
│  .env (secrets injected at runtime)  │
└──────────────────────────────────────┘
          │                  │
          ▼                  ▼
    PostgreSQL          Quality Check API
    (internal DB)       (internal service, self-signed cert)
          │
          ▼
    SMTP Relay
    (company mail)
```

> **Note:** For v1 the service runs as a single long-lived Python process. Containerisation (Docker/Kubernetes) is recommended for production but is outside the scope of this design.

---

## 8. Error Handling Strategy

| Failure Point | Response |
|---------------|----------|
| DB down at startup | Fail fast — log critical error, exit process |
| SMTP misconfigured at startup | Fail fast — `validate_config()` raises; service exits with code 1 |
| DB down during run | Log error, attempt to complete run, skip timestamp update |
| API call non-2xx | `ApiCallError` raised; log `(group, state, status_code, body_preview)`; skip pair |
| API call timeout | `ApiCallError` raised; log `(group, state, timeout_seconds)`; skip pair |
| Connection error | `ApiCallError` raised; log `(group, state, error)`; skip pair |
| Unexpected API response shape | `ApiCallError` raised; log `(group, state, response_preview)`; skip pair |
| All API calls fail | Send failure notification email, no attachment; audit status `FAILED` |
| Email send fails | Log error; set `email_ok=False`; continue to DB update; audit status `EMAIL_FAILED` |
| Audit log insert fails | Log `JOB_RUN_LOG_FAILED` and swallow — must never block email delivery |
| Malformed `config_context` | Log warning at startup, skip job registration |
| Job disabled in DB at execution time | Early exit from `execute()` after config re-fetch; nothing sent |

---

## 9. Concurrency Considerations

- APScheduler can fire multiple different jobs simultaneously (e.g., if two cron schedules align).
- Each job runs independently in its own execution context.
- DB connections are opened per-operation and closed immediately after (context manager pattern in `AIMSMetaDB`).
- No shared mutable state between jobs — no locking required in v1.
