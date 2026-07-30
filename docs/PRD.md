# Product Requirements Document (PRD)
## QRG Cron System

| Field | Value |
|-------|-------|
| Document Version | 1.4 |
| Date | 2026-07-30 |
| Status | Updated — reflects development decisions |
| Author | QRG Platform Team |

### Revision History

| Version | Change |
|---------|--------|
| 1.0 | Initial draft |
| 1.1 | Report format changed from CSV to two-sheet Excel (.xlsx); API response structure confirmed and documented; SSL verification disabled for internal API; config_context `statuses` field added; `recipients` key spelling confirmed |
| 1.2 | Excel report extended to three sheets (Pivot + Summary + Details) with hyperlink drill-down; FR-009 added for run audit logging to `aims_meta.qrg_cron_jobs`; AC-011 added |
| 1.3 | API fan-out changed from Cartesian product (group×status) to one call per group with post-call state filter; API payload simplified to `{"assignment_group": ...}`; grading and quality scoring fields added to report (Grade, Quality%, Score, Remarks); NA check status added to Pivot and Summary; email body enriched with pass rate, grade distribution, and per-group quality stats; audit row status values updated to `COMPLETED`/`FAILED`; `[PARTIAL]` subject tag added; AC-001 corrected |
| 1.4 | Reverted to Cartesian product fan-out: each (group, state) pair generates one API call with both fields in the payload; post-call state filter removed (FR-002, FR-003); `EMAIL_FAILED` audit status added (FR-009); SMTP startup validation added (FR-005); AC-001 corrected; AC-015 added |

---

## 1. Product Overview

The QRG Cron System is a Python-based background service that reads job configurations from a PostgreSQL database, runs on an internal APScheduler loop, calls a custom Quality Check API for each assignment group and ticket status combination, aggregates the results into a three-sheet Excel report with pivot drill-down, emails the report to configured recipients, and writes an audit row to the database after each run.

---

## 2. User Personas

### Persona 1 — QRG Analyst (Config Author)
Inserts and manages rows in `aims_meta.qrg_job_configs`. Needs simple, predictable fields to control what gets checked, when, and who receives the report. Does not write code.

### Persona 2 — Assignment Group Owner / Lead (Report Recipient)
Receives the emailed Excel report at a cadence relevant to their team. Needs a structured, filterable report with a quick summary view and full check detail — primarily consumed in Excel.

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
5. Log each registered job name and its next computed fire time (derived via `croniter`).
6. Start the APScheduler blocking loop.

---

### FR-002 — Job Execution

When a scheduled job fires, the system must:

1. Re-fetch the latest config from the DB for that job (to pick up any updates since startup).
2. Parse `config_context` to extract `assignment_group[]`, `statuses[]`, and `recipients[]`.
3. Make one API call per `(assignment_group, state)` pair — the Cartesian product of all configured groups and statuses (see FR-003).
4. Each API call receives both the group and the state — no post-call filtering needed.
5. Collect all successful responses; skip and log any pair failures (see FR-006).
6. Flatten and merge all results into an in-memory Excel report (see FR-004).
7. Send one email with the Excel report attached to all configured recipients (see FR-005).
8. Update `last_run_at` and `next_run_at` in the database.
9. Write one audit row to `aims_meta.qrg_cron_jobs` (see FR-009).
10. Log a completion summary.

---

### FR-003 — API Payload Construction

For each `(assignment_group, state)` pair (Cartesian product of `assignment_groups` × `statuses`), construct the following JSON payload:

| Field | Value |
|-------|-------|
| `assignment_group` | Current group string from config |
| `state` | Current status string from config |

> **Note:** The total number of API calls equals `len(assignment_groups) × len(statuses)`. Each call targets one specific pair; the API returns tickets matching both the group and the state. No post-call filtering is required.

> **Note:** SSL certificate verification is disabled (`verify=False`) as the internal API uses a self-signed certificate. `InsecureRequestWarning` is suppressed to keep logs clean.

---

### FR-004 — Excel Report Generation

The report is a three-sheet `.xlsx` file built in memory using `openpyxl`. The Pivot sheet is active on open.

#### Sheet 1 — Pivot
Aggregated view grouped by `(assignment_group, state)`. Intended for a quick quality-status overview.

| Column | Source |
|--------|--------|
| Assignment Group | Aggregation key |
| State | Aggregation key |
| PASS | Count of PASS check results for this group/state |
| FAIL | Count of FAIL check results for this group/state |
| NA | Count of NA check results for this group/state |
| Total | PASS + FAIL + NA |

- Subtotal rows are emitted per assignment group (bold, light-blue fill).
- Grand Total row is emitted at the end (bold, dark-blue fill, white text).
- Label cells (Assignment Group and State columns) are hyperlinks that navigate directly to the first matching row in the Details sheet.

#### Sheet 2 — Summary
One row per ticket. Intended for lead-level review.

| Column | Source |
|--------|--------|
| Ticket Number | API response (hyperlink to ticket URL if available) |
| Assignment Group | API response |
| State | Ticket state from API response |
| QC Status | Derived: `Failure` if any checks failed, otherwise `Success` |
| Grade | Ticket grade from API grading (A / B / C / D / F) |
| Quality % | Quality percentage score from API grading |
| Score | `Obtained Score / Maximum Score` from API grading |
| Remarks | Grading remarks from API response |
| Total Checks | `summary.Total` |
| Passed | `summary.Passed` |
| Failed | `summary.Failed` |
| NA | `summary.NA` |
| Failed Checks | Comma-separated list of failed check names |

#### Sheet 3 — Details
One row per check result per ticket. Full audit trail.

| Column | Source |
|--------|--------|
| Ticket Number | API response |
| Assignment Group | API response |
| State | Ticket state from API response |
| Check Name | Check result |
| Check Status | `PASS` / `FAIL` / `NA` |
| Mandatory | Boolean — whether the check is mandatory |
| Message | Check result message |
| Fix | Remediation hint from check details (if present) |
| Priority | Ticket priority from check details (if present) |
| Created On | Ticket creation date from check details (if present) |
| Resolved At | Ticket resolution date from check details (if present) |

#### Formatting
- Headers: bold white text on dark blue background
- `PASS` / `Success` cells: green fill (`#C6EFCE`)
- `FAIL` / `Failure` cells: red fill (`#FFC7CE`)
- `NA` cells: grey fill (`#EDEDED`)
- Grade cells: green (A/B), yellow (C), red (D/F)
- Subtotal rows: bold, light-blue fill
- Grand Total row: bold, dark-blue fill, white text
- Top row frozen (scroll lock)
- Column widths auto-sized (max 60 characters)

#### Other Rules
- Report built in memory (no disk writes) using `io.BytesIO`
- Results from all `(group, status)` pairs merged into one report per run
- Report attached to email — not embedded in body
- If all API calls return empty results, report is not generated; failure notification email sent instead

---

### FR-005 — Email Delivery

| Element | Specification |
|---------|---------------|
| Subject (with data) | `QRG Quality Report — {job_name} — {YYYY-MM-DD HH:MM} UTC` |
| Subject (no data) | Appended with `[NO DATA]` |
| Subject (partial failure) | Appended with `[PARTIAL]` |
| Body | Plain text and HTML: job name, run timestamp, pairs fetched, ticket pass/fail counts, pass rate, average quality score, grade distribution, per-group check breakdown, list of any pairs that failed |
| Attachment | `{job_name}_{YYYY-MM-DD}_{HHMM}.xlsx` |
| MIME Type | `application/vnd.openxmlformats-officedocument.spreadsheetml.sheet` |
| Recipients | Sourced from `config_context.recipients` |
| Sender | Configured via `SMTP_SENDER` environment variable |
| SMTP validation | `SMTP_HOST` and `SMTP_SENDER` are checked at startup; service exits with code 1 if either is missing |

---

### FR-006 — Failure Handling

| Failure Scenario | Behaviour |
|------------------|-----------|
| Single API call fails (network error, non-2xx, timeout) | `ApiCallError` raised; log `(group, state, error_message)`; skip pair; continue to next |
| All API calls fail | Send notification email to recipients with no attachment |
| Email send fails | Log the error; set `email_ok=False`; continue to DB update and audit logging; audit status becomes `EMAIL_FAILED` |
| DB unreachable at startup | Service must not start; emit a clear error and exit |
| SMTP misconfigured at startup | Service must not start; emit a clear error and exit (code 1) |
| DB unreachable during a run | Log error; attempt to complete the run; skip the `last_run_at` update |

---

### FR-007 — Job State Updates

After each run, the system must update the following columns in `aims_meta.qrg_job_configs`:

| Column | Value |
|--------|-------|
| `last_run_at` | Timestamp at run completion |
| `next_run_at` | Next fire time computed via `croniter` from the `cron_expression` |
| `updated_at` | Current timestamp |

---

### FR-008 — Enable / Disable Jobs

- Only jobs with `enabled = TRUE` are registered at startup.
- Disabling a job requires updating `enabled = FALSE` in the DB and restarting the service.
- Dynamic reload without restart is deferred to v2.

---

### FR-009 — Run Audit Logging

After each job execution (regardless of success or failure), the system must write one row to `aims_meta.qrg_cron_jobs` containing:

| Field | Value |
|-------|-------|
| `job_id` | Job name string |
| `config_id` | Integer ID from `qrg_job_configs` |
| `status` | `"COMPLETED"` / `"FAILED"` |
| `scheduled_at` | Most recent past scheduled fire time (computed via `croniter.get_prev()`) |
| `started_at` | UTC timestamp at job entry |
| `completed_at` | UTC timestamp captured after email send |
| `retry_count` | `0` (reserved for future retry support) |
| `payload` | JSONB: `{ total_groups, successful_groups, failed_groups[], total_records }` |
| `error_message` | Joined error strings for failed groups; `NULL` if all groups succeeded |
| `created_by` | `"system"` |
| `created_at` | Database `NOW()` |

**Status rules:**
- `"COMPLETED"` — at least one pair returned data and email was sent successfully
- `"EMAIL_FAILED"` — at least one pair returned data but the email failed to send
- `"FAILED"` — every pair failed (no data collected)

**Error handling:** A failure to write the audit row must be logged (`JOB_RUN_LOG_FAILED`) but must never block email delivery or propagate to the caller.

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

> **Note:** The key is `recipients` (not `recepients`). A typo in early data was corrected via DB migration using the JSONB `-` operator to remove the incorrect key.

---

## 5. Acceptance Criteria

| ID | Criteria |
|----|----------|
| AC-001 | Given a job with 2 groups and 3 statuses, exactly 6 API calls are made (one per (group, state) pair); each call's payload contains both `assignment_group` and `state` |
| AC-002 | A failed API call is logged and excluded from the report; remaining results are included |
| AC-003 | Recipients receive exactly one email with one `.xlsx` attachment per cron run |
| AC-004 | `last_run_at` and `next_run_at` are updated in the DB after every run |
| AC-005 | A job with `enabled = FALSE` is never registered or executed |
| AC-006 | Email subject and attachment filename contain the job name and run timestamp |
| AC-007 | If all API calls fail, recipients receive a notification email with no attachment |
| AC-008 | Summary sheet has one row per incident; Details sheet has one row per check result per incident |
| AC-009 | Re-fetching config at fire time reflects changes made to the DB since startup |
| AC-010 | PASS cells are green and FAIL cells are red in all report sheets |
| AC-011 | After each run, exactly one row exists in `aims_meta.qrg_cron_jobs` with the correct `status` (`COMPLETED`/`FAILED`), `scheduled_at`, `started_at`, `completed_at`, and `payload` |
| AC-012 | A failure to insert the audit row is logged but does not prevent the email from being sent |
| AC-013 | Clicking a label cell in the Pivot sheet navigates to the first matching row in the Details sheet |
| AC-014 | Email body includes pass rate, average quality score, grade distribution, and per-group check breakdown |
| AC-015 | Service startup fails with exit code 1 and a clear error if `SMTP_HOST` or `SMTP_SENDER` env vars are missing |
| AC-016 | A disabled job (`enabled = FALSE`) that fires does not produce a report or send an email; early exit is logged |

---

## 6. Dependencies

| Dependency | Purpose |
|------------|---------|
| PostgreSQL DB (`aims_meta.qrg_job_configs`) | Source of job configurations |
| Custom Quality Check API | Provides ticket quality check data (internal, self-signed cert) |
| SMTP Mail Relay | Delivers email reports |
| APScheduler | In-process scheduling engine |
| openpyxl | Excel report generation |
| croniter | Next-run-time computation at job registration |

---

## 7. Open Items

| Item | Owner | Target | Status |
|------|-------|--------|--------|
| Decision on `start_date` / `end_date` activation | QRG Analyst | v2 | Open |
| Dynamic job reload without restart | Platform Team | v2 | Open |
| API authentication mechanism | QRG API Team | v2 | Open |
