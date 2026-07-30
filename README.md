# QRG Cron Service

A Python background service that runs Quality Review Group (QRG) checks on ServiceNow incident queues on a configurable schedule, generates a three-sheet Excel report, and emails it to configured recipients.

## How it works

1. On startup the service reads all enabled job configs from PostgreSQL and registers them with APScheduler.
2. At each scheduled time, it calls the internal Quality Check API once per `(assignment_group, state)` pair.
3. Results are aggregated into an in-memory `.xlsx` report (Pivot + Summary + Details sheets).
4. The report is emailed to the configured recipients with pass rate, grade distribution, and per-group stats.
5. A run audit row is written to the database after each execution.

---

## Prerequisites

| Requirement | Notes |
|-------------|-------|
| Python 3.10+ | |
| PostgreSQL | `aims_meta` schema with the two tables below |
| SMTP relay | Port 587, STARTTLS |
| Quality Check API | Internal service; self-signed cert (SSL verification disabled) |

---

## Project structure

```
QRG-cron/
├── main.py                    Entry point
├── constants.py               Shared string/colour constants
├── requirements.txt
├── .env.example               Copy to .env and fill in values
├── scheduler/
│   └── loader.py              Reads DB, registers APScheduler jobs
├── jobs/
│   └── qrg_job.py             Orchestrates one complete run
├── clients/
│   └── qc_api_client.py       HTTP client — POSTs to the QC API
├── builders/
│   └── report_builder.py      Builds three-sheet Excel report in memory
├── notifications/
│   └── email_sender.py        Sends email with .xlsx attachment via SMTP
├── db/
│   └── aims_meta_db.py        All PostgreSQL operations
├── models/
│   └── job_config.py          Validated job configuration dataclass
├── utils/
│   └── logger.py              Logging setup
├── tests/                     pytest test suite (91 tests)
└── docs/                      BRD, PRD, HLD, LLD, NFR, SYSTEM_DESIGN, USER_FLOW
```

---

## Setup

### 1. Clone and create a virtual environment

```bash
git clone https://github.com/fayazm01/qrg-cron
cd QRG-cron

python -m venv .venv
# Windows
.venv\Scripts\activate
# Linux / macOS
source .venv/bin/activate
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Configure environment variables

```bash
cp .env.example .env
```

Edit `.env`:

```ini
# Database
DB_HOST=localhost
DB_PORT=5432
DB_DATABASE=aims_meta
DB_USER=postgres
DB_PASSWORD=your_password_here
DB_OPTIONS=

# SMTP
SMTP_HOST=smtp.company.com
SMTP_PORT=587
SMTP_SENDER=qrg-noreply@company.com

# Quality Check API
QC_API_BASE_URL=https://internal-api.company.com/quality-check
QC_API_TIMEOUT=60
```

`SMTP_HOST` and `SMTP_SENDER` are validated at startup — the service will not start if either is missing.

### 4. Set up the database tables

The service expects two tables in the `aims_meta` schema.

**Job configuration table:**

```sql
CREATE TABLE aims_meta.qrg_job_configs (
    id               SERIAL PRIMARY KEY,
    job_name         VARCHAR(255) UNIQUE NOT NULL,
    job_type         VARCHAR(50)  DEFAULT 'scheduled',
    cron_expression  VARCHAR(100) NOT NULL,
    enabled          BOOLEAN      DEFAULT TRUE,
    config_context   JSONB        NOT NULL,
    last_run_at      TIMESTAMP,
    next_run_at      TIMESTAMP,
    created_by       VARCHAR(100),
    created_at       TIMESTAMP    DEFAULT NOW(),
    updated_by       VARCHAR(100),
    updated_at       TIMESTAMP
);
```

**Run audit table:**

```sql
CREATE TABLE aims_meta.qrg_cron_jobs (
    id             SERIAL PRIMARY KEY,
    job_id         VARCHAR(255),
    config_id      INTEGER REFERENCES aims_meta.qrg_job_configs(id),
    status         VARCHAR(50),
    scheduled_at   TIMESTAMP,
    started_at     TIMESTAMP,
    completed_at   TIMESTAMP,
    retry_count    INTEGER DEFAULT 0,
    payload        JSONB,
    error_message  TEXT,
    created_by     VARCHAR(100),
    created_at     TIMESTAMP DEFAULT NOW()
);
```

**Minimum DB permissions required:**

```sql
GRANT SELECT, UPDATE ON aims_meta.qrg_job_configs TO <db_user>;
GRANT INSERT ON aims_meta.qrg_cron_jobs TO <db_user>;
```

---

## Adding a job

Insert a row into `aims_meta.qrg_job_configs`:

```sql
INSERT INTO aims_meta.qrg_job_configs (
    job_name, job_type, cron_expression, enabled, config_context
) VALUES (
    'QRG_CRON_001',
    'scheduled',
    '0 8 * * 1',   -- Every Monday at 08:00
    TRUE,
    '{
        "recipients":       ["lead@company.com", "analyst@company.com"],
        "assignment_group": ["GBL-ELSP", "GBL-ELSP L2"],
        "statuses":         ["New", "Open", "In Progress"]
    }'
);
```

**`config_context` fields:**

| Field | Type | Description | Valid values |
|-------|------|-------------|--------------|
| `recipients` | `string[]` | Email addresses to receive the report | Valid email addresses |
| `assignment_group` | `string[]` | ServiceNow assignment groups to check | Any valid group name |
| `statuses` | `string[]` | Ticket statuses to include | `New`, `Open`, `In Progress`, `On Hold`, `Resolved`, `Closed` |

After inserting or modifying a job, **restart the service** to pick up the change.

To disable a job without deleting it:

```sql
UPDATE aims_meta.qrg_job_configs SET enabled = FALSE WHERE job_name = 'QRG_CRON_001';
```

---

## Running the service

```bash
python main.py
```

The service logs to stdout. On startup you will see:

```
QRG Cron Service starting
Registered job=QRG_CRON_001 cron="0 8 * * 1" — next run at 2026-07-30 08:00 UTC
Scheduler starting with 1 registered job(s)
```

Stop with `Ctrl+C`.

### Running as a background process (Linux)

```bash
nohup python main.py >> /var/log/qrg-cron.log 2>&1 &
```

Or configure a systemd unit / Docker restart policy for production use.

---

## Running tests

```bash
pytest
```

All 91 tests should pass. The suite covers:

| Test file | What it covers |
|-----------|----------------|
| `tests/test_flatten.py` | `QCApiClient._flatten` and `call()` input validation |
| `tests/test_report_builder.py` | Sheet count, row count, hyperlinks, grade fills |
| `tests/test_job_config.py` | `JobConfig.from_db_row` — all validation rules |
| `tests/test_email_sender.py` | SMTP calls, headers, attachment, `validate_config` |
| `tests/test_run_stats.py` | `_compute_run_stats` — pass rate, grades, group stats |

---

## Email output

Recipients receive one email per run:

- **Subject:** `QRG Quality Report — QRG_CRON_001 — 2026-07-30 08:00 UTC`
- **Subject suffixes:** `[NO DATA]` if all API calls returned no results; `[PARTIAL]` if some groups failed
- **Body:** HTML with metric tiles (Tickets Reviewed / Passed / Failed / Pass Rate), average quality score, grade distribution (A–F), and a per-group breakdown table
- **Attachment:** `QRG_CRON_001_2026-07-30_0800.xlsx`

The Excel report has three sheets:

| Sheet | Contents |
|-------|----------|
| **Pivot** | PASS / FAIL / NA counts by assignment group and state; label cells link to Details rows |
| **Summary** | One row per ticket — grade, quality %, score, failed check list |
| **Details** | One row per check result — check name, status, message, fix hint, priority |

---

## Audit trail

Every run writes one row to `aims_meta.qrg_cron_jobs`:

| Status | Meaning |
|--------|---------|
| `COMPLETED` | At least one pair returned data and email was sent |
| `EMAIL_FAILED` | Data collected but email delivery failed |
| `FAILED` | All API calls failed — no data, no attachment |

Query recent runs:

```sql
SELECT job_id, status, scheduled_at, started_at, completed_at, error_message
FROM aims_meta.qrg_cron_jobs
ORDER BY created_at DESC
LIMIT 20;
```

---

## Troubleshooting

**Service won't start — `SMTP configuration error`**
`SMTP_HOST` or `SMTP_SENDER` is missing from `.env`. Both are required.

**Service won't start — `Failed to load jobs from DB`**
Check DB credentials and that the `aims_meta` schema and tables exist.

**No jobs registered**
No rows in `qrg_job_configs` have `enabled = TRUE`, or all rows failed validation. Check the startup logs for `Skipping job=...` warnings.

**`[PARTIAL]` in email subject**
One or more `(assignment_group, state)` API calls failed. The error detail is in the email body and in `aims_meta.qrg_cron_jobs.error_message`.

**`[NO DATA]` in email subject**
All API calls returned empty results or all failed. Check `QC_API_BASE_URL` is correct and the API is reachable.

**Email not arriving**
Check `SMTP_HOST`, `SMTP_PORT`, and `SMTP_SENDER` in `.env`. The `EMAIL_FAILED` event appears in logs if SMTP rejected the connection.
