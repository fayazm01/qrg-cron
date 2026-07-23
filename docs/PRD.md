# Product Requirements Document (PRD)
## QRG Cron System

| Field | Value |
|-------|-------|
| Document Version | 1.0 |
| Date | 2026-07-20 |
| Status | Draft for Review |
| Author | QRG Platform Team |

---

## 1. Product Overview

The QRG Cron System is a Python-based background service that reads job configurations from a PostgreSQL database, runs on an internal APScheduler loop, calls a custom Quality Check API for each assignment group and ticket status combination, aggregates the results into a single CSV, and emails the report to configured recipients.

---

## 2. User Personas

### Persona 1 — QRG Analyst (Config Author)
Inserts and manages rows in `aims_meta.qrg_job_configs`. Needs simple, predictable fields to control what gets checked, when, and who receives the report. Does not write code.

### Persona 2 — Assignment Group Owner (Report Recipient)
Receives the emailed CSV at a cadence relevant to their team. Needs the report to be timely, clearly formatted, and scoped to their group and relevant statuses.

### Persona 3 — Platform Engineer (System Operator)
Deploys and monitors the cron service. Needs structured logging, graceful failure handling, and no manual intervention for normal steady-state operation.

---

## 3. Functional Requirements

### FR-001 — Scheduler Bootstrap

On service startup, the system must:

1. Connect to the PostgreSQL database.
2. Query all rows in `aims_meta.qrg_job_configs` where `enabled = TRUE`.
3. Parse each row into a `JobConfig` object.
4. Register each job with APScheduler using the stored `cron_expression`.
5. Log each registered job name and its computed next fire time.
6. Start the APScheduler blocking loop.

---

### FR-002 — Job Execution

When a scheduled job fires, the system must:

1. Re-fetch the latest config from the DB for that job (to pick up any updates since startup).
2. Parse `config_context` to extract `assignment_group[]`, `statuses[]`, and `recipients[]`.
3. Compute the Cartesian product: one API call per `(assignment_group, status)` pair.
4. Call the Quality Check API for each pair (see FR-003).
5. Collect all successful responses; skip and log any failures (see FR-006).
6. Merge all records into a single in-memory CSV (see FR-004).
7. Send one email with the CSV attached to all configured recipients (see FR-005).
8. Update `last_run_at` and `next_run_at` in the database.
9. Log a completion summary.

---

### FR-003 — API Payload Construction

For each `(assignment_group, status)` pair, construct the following JSON payload:

| Field | Value |
|-------|-------|
| `incident_numbers` | `[]` (empty array) |
| `assignment_group` | Current group string from config |
| `start_date` | `null` |
| `end_date` | `null` |
| `state` | Current status string from config |
| `created_by` | `"system"` |
| `requestor_email` | `null` |

> **Note:** `start_date` and `end_date` are `null` in v1. The field is reserved for future configuration where the date range may be derived from the cron schedule (e.g., last 24 hours).

---

### FR-004 — CSV Generation

- CSV content and column structure are entirely determined by the Quality Check API response schema.
- Results from all `(group, status)` pairs must be combined into one CSV file per run.
- The CSV must be built in memory (no disk writes).
- Column headers are derived from the keys of the API response records.
- If records from different pairs have inconsistent keys, the union of all keys is used as headers; missing values default to an empty string.
- The CSV must be attached to the email — not embedded in the body.

---

### FR-005 — Email Delivery

| Element | Specification |
|---------|---------------|
| Subject | `QRG Quality Report — {job_name} — {YYYY-MM-DD HH:MM} UTC` |
| Body | Plain text summary: job name, run timestamp, total records included, list of any skipped `(group, status)` pairs |
| Attachment | `{job_name}_{YYYY-MM-DD}_{HHMM}.csv` |
| Recipients | Sourced from `config_context.recipients` |
| Sender | Configured via `SMTP_SENDER` environment variable |

---

### FR-006 — Failure Handling

| Failure Scenario | Behaviour |
|------------------|-----------|
| Single API call fails (network error, non-2xx, timeout) | Log `(group, status, error_message)`; skip pair; continue to next |
| All API calls fail | Send notification email to recipients with no CSV attachment |
| Email send fails | Log the error and raise; do not silently swallow |
| DB unreachable at startup | Service must not start; emit a clear error and exit |
| DB unreachable during a run | Log error; attempt to complete the run; skip the `last_run_at` update |

---

### FR-007 — Job State Updates

After each run, the system must update the following columns in `aims_meta.qrg_job_configs`:

| Column | Value |
|--------|-------|
| `last_run_at` | Timestamp at run completion |
| `next_run_at` | Next scheduled fire time as computed by APScheduler |
| `updated_at` | Current timestamp |

---

### FR-008 — Enable / Disable Jobs

- Only jobs with `enabled = TRUE` are registered at startup.
- Disabling a job requires updating `enabled = FALSE` in the DB and restarting the service.
- Dynamic reload without restart is deferred to v2.

---

## 4. Configuration Schema (`config_context`)

The `config_context` column stores a JSON object with the following structure:

```json
{
  "recipients": ["user1@domain.com", "user2@domain.com"],
  "assignment_group": ["GBL-ELSP", "GBL-ELSP L2"],
  "statuses": ["New", "Open", "In Progress"]
}
```

| Field | Type | Required | Valid Values |
|-------|------|----------|--------------|
| `recipients` | array of strings | Yes | Valid email addresses |
| `assignment_group` | array of strings | Yes | Valid ServiceNow assignment group names |
| `statuses` | array of strings | Yes | `New`, `Open`, `In Progress`, `On Hold`, `Resolved`, `Closed` |

---

## 5. Acceptance Criteria

| ID | Criteria |
|----|----------|
| AC-001 | Given a job with 2 groups and 3 statuses, exactly 6 API calls are made per run |
| AC-002 | A failed API call is logged and excluded from the CSV; remaining results are included |
| AC-003 | Recipients receive exactly one email with one CSV attachment per cron run |
| AC-004 | `last_run_at` and `next_run_at` are updated in the DB after every run |
| AC-005 | A job with `enabled = FALSE` is never registered or executed |
| AC-006 | Email subject and attachment filename contain the job name and run timestamp |
| AC-007 | If all API calls fail, recipients receive a notification email with no attachment |
| AC-008 | CSV columns are derived from the API response — no hardcoded field names |
| AC-009 | Re-fetching config at fire time reflects changes made to the DB since startup |

---

## 6. Dependencies

| Dependency | Purpose |
|------------|---------|
| PostgreSQL DB (`aims_meta.qrg_job_configs`) | Source of job configurations |
| Custom Quality Check API | Provides ticket quality check data |
| SMTP Mail Relay | Delivers email reports |
| APScheduler | In-process scheduling engine |

---

## 7. Open Items

| Item | Owner | Target |
|------|-------|--------|
| Confirm Quality Check API response schema | QRG API Team | Before development |
| Confirm SMTP relay host and credentials | Platform Team | Before development |
| Decision on `start_date` / `end_date` activation | QRG Analyst | v2 |
| Dynamic job reload without restart | Platform Team | v2 |
