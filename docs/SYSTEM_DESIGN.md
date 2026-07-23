# System Design
## QRG Cron System

| Field | Value |
|-------|-------|
| Document Version | 1.0 |
| Date | 2026-07-20 |
| Status | Draft for Review |

---

## 1. System Overview

The QRG Cron System is a single Python process that self-schedules using APScheduler, driven by job configurations stored in a PostgreSQL database. At each scheduled interval it calls an internal Quality Check API for every `(assignment_group, status)` pair defined in the job config, aggregates the results, and delivers a CSV report via email.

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
│  │  (reads DB)       │            │  (POST per group×status)     │  │
│  └───────────────────┘            └──────────────────────────────┘  │
│                                             │                      │
│                                             │ results              │
│                                             ▼                      │
│                                   ┌──────────────────────────────┐  │
│                                   │       CSV Builder            │  │
│                                   │  (in-memory merge)           │  │
│                                   └──────────────────────────────┘  │
│                                             │                      │
│                                             │ csv bytes            │
│                                             ▼                      │
│                                   ┌──────────────────────────────┐  │
│                                   │       Email Sender           │  │
│                                   │  (SMTP with attachment)      │  │
│                                   └──────────────────────────────┘  │
│                                             │                      │
│                                             │ update timestamps    │
│                                             ▼                      │
│                                   ┌──────────────────────────────┐  │
│                                   │       DB Handler             │  │
│                                   │  (AIMSMetaDB / psycopg2)     │  │
│                                   └──────────────────────────────┘  │
└─────────────────────────────────────────────────────────────────────┘
          │                    │                       │
          ▼                    ▼                       ▼
   PostgreSQL DB        Quality Check API       SMTP Mail Server
   aims_meta            (Internal HTTP)         (Company relay)
   .qrg_job_configs
```

---

## 2. Component Descriptions

| Component | Responsibility |
|-----------|----------------|
| **APScheduler** | In-process scheduler; fires registered jobs at their cron-defined time |
| **Scheduler Loader** | Reads all enabled jobs from DB at startup; registers each with APScheduler |
| **Job Executor** | Orchestrates a single run: reads config, fans out API calls, builds CSV, sends email, updates DB |
| **API Client** | Constructs the payload and makes one HTTP POST per `(group, status)` pair |
| **CSV Builder** | Accepts a list of API response records; returns an in-memory UTF-8 CSV |
| **Email Sender** | Sends one email per run with the CSV as an attachment via SMTP |
| **DB Handler** | Manages PostgreSQL connections and all SQL interactions (existing `AIMSMetaDB` class, extended) |

---

## 3. Data Flow

```
Step 1 — Startup
  DB (qrg_job_configs) ──► Scheduler Loader ──► APScheduler (register jobs)

Step 2 — At scheduled time
  APScheduler ──fires──► Job Executor

Step 3 — Config load
  Job Executor ──► DB Handler ──► DB (re-fetch latest config for job_id)

Step 4 — Fan-out API calls
  Job Executor ──► API Client ──POST (group, status payload)──► Quality Check API
  Quality Check API ──JSON response──► API Client ──► Job Executor (accumulate records)

Step 5 — CSV generation
  Job Executor ──records list──► CSV Builder ──in-memory CSV bytes──► Job Executor

Step 6 — Email delivery
  Job Executor ──► Email Sender ──SMTP + attachment──► Recipients

Step 7 — State update
  Job Executor ──► DB Handler ──UPDATE last_run_at, next_run_at──► DB
```

---

## 4. Technology Stack

| Layer | Technology | Notes |
|-------|-----------|-------|
| Language | Python 3.x | |
| Scheduler | APScheduler | `BlockingScheduler` with `CronTrigger` |
| Database Driver | psycopg2 | Existing `AIMSMetaDB` class |
| HTTP Client | `requests` | Calls the Quality Check API |
| CSV Generation | `csv` + `io.StringIO` | In-memory, no disk writes |
| Email | `smtplib` + `email.message` | Existing `send_email` utility, extended |
| Config / Secrets | `python-dotenv` | `.env` file |
| Logging | Python `logging` | Structured log output |

---

## 5. External Integrations

### 5.1 Quality Check API

| Property | Value |
|----------|-------|
| Type | Custom internal HTTP REST API |
| Method | `POST` |
| Auth | TBD (to be confirmed with API team) |
| Timeout | 30 seconds per call |
| Error handling | Non-2xx → log and skip; timeout → log and skip |

**Request payload per call:**
```json
{
  "incident_numbers": [],
  "assignment_group": "<group>",
  "start_date": null,
  "end_date": null,
  "state": "<status>",
  "created_by": "system",
  "requestor_email": null
}
```

**Response:** JSON array of ticket quality check records. Column structure determined by the API.

---

### 5.2 PostgreSQL Database

| Property | Value |
|----------|-------|
| Schema | `aims_meta` |
| Table | `qrg_job_configs` |
| Driver | psycopg2 |
| Connection | Pooled via context manager in `AIMSMetaDB` |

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
| `QC_API_TIMEOUT` | HTTP request timeout in seconds (default: 30) |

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
    (internal DB)       (internal service)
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
| DB down at startup | Fail fast — log error, exit process |
| DB down during run | Log error, attempt to complete run, skip timestamp update |
| API call non-2xx | Log `(group, status, status_code, body)`, skip pair |
| API call timeout | Log `(group, status, timeout_seconds)`, skip pair |
| All API calls fail | Send failure notification email, no attachment |
| Email send fails | Log and raise; no silent swallow |
| Malformed `config_context` | Log warning at startup, skip job registration |

---

## 9. Concurrency Considerations

- APScheduler can fire multiple different jobs simultaneously (e.g., if two cron schedules align).
- Each job runs independently in its own execution context.
- DB connections are opened per-operation and closed immediately after (context manager pattern in `AIMSMetaDB`).
- No shared mutable state between jobs — no locking required in v1.
