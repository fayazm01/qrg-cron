# Low Level Design (LLD)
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
| 1.1 | API client updated to handle nested response and flatten to flat records; `csv_builder` replaced by `report_builder` (two-sheet Excel); email MIME type updated; loader next-run logic updated to use `croniter`; attachment filename updated to `.xlsx` |
| 1.2 | `report_builder` extended to three sheets (Pivot + Summary + Details) with pivot aggregation and hyperlink drill-down; `insert_job_run` added to `AIMSMetaDB`; `_log_job_run` helper added to `qrg_job.py`; `qrg_cron_jobs` table documented; logging events updated |
| 1.3 | `QCApiClient.call()` signature changed to per-group only (no `status` parameter); payload simplified; `_flatten()` updated with ticket_number/ticket_url/grading fields and NA-status handling; `call()` now returns tuple `(rows, success_count, total)`; Pivot adds NA column; Summary adds Grade/Quality%/Score/Remarks/NA columns; `_log_job_run` status values changed to `COMPLETED`/`FAILED`; payload fields changed from pairs to groups; `STATE_FILTER` logging event added; email body enriched with quality stats |
| 1.4 | `constants.py` added (§0); `call()` updated to accept `state` arg and send it in payload (§4.2); `_flatten()` signature updated with `state` param (§4.3); `ApiCallError` replaces `TimeoutError`/`ConnectionError`/`RuntimeError` in error table; empty/None input validation row added; `update_run_timestamps` error handling corrected — raises, not swallows (§2.4); `_MISFIRE_GRACE_SECONDS` constant name used in loader (§3.2); duplicate job warning added (§3.2); `email_sender` section replaced with unified `send_email` + `validate_config()` (§6); `_log_job_run` updated with `email_ok` flag and three audit statuses (§7.3); `JOB_SKIPPED` event added (§8) |

---

## 0. `constants.py` — Shared Constants

Central module imported by `qrg_job.py`, `report_builder.py`, and `qc_api_client.py`. Contains:

| Name | Type | Value |
|------|------|-------|
| `PASS` | str | `"PASS"` |
| `FAIL` | str | `"FAIL"` |
| `NA` | str | `"NA"` |
| `SUCCESS` | str | `"Success"` |
| `FAILURE` | str | `"Failure"` |
| `BLUE_HEADER` | str | `"2F5496"` |
| `GREEN_PASS` | str | `"C6EFCE"` |
| `RED_FAIL` | str | `"FFC7CE"` |
| `YELLOW_WARN` | str | `"FFEB9C"` |
| `GRADE_COLOUR` | dict[str,str] | Grade letter → hex fill colour |
| `GRADE_LABELS` | dict[str,str] | Grade letter → label text |

---

## 1. `models/job_config.py` — JobConfig

### 1.1 Fields

| Field | Type | Source |
|-------|------|--------|
| `id` | `int` | `qrg_job_configs.id` |
| `job_name` | `str` | `qrg_job_configs.job_name` |
| `cron_expression` | `str` | `qrg_job_configs.cron_expression` |
| `enabled` | `bool` | `qrg_job_configs.enabled` |
| `recipients` | `list[str]` | `config_context["recipients"]` |
| `assignment_groups` | `list[str]` | `config_context["assignment_group"]` |
| `statuses` | `list[str]` | `config_context["statuses"]` |

### 1.2 Constructor / Factory Method

**`JobConfig.from_db_row(row: dict) → JobConfig`**

- Accepts a `RealDictCursor` row dict from psycopg2.
- Parses `config_context` from JSON string if not already a dict (PostgreSQL JSONB may be returned as either).
- Calls `_validate()` before returning.
- Raises `ValueError` on any validation failure (caught by loader — job is skipped, not crashed).

### 1.3 Validation Rules

| Field | Rule |
|-------|------|
| `recipients` | Non-empty list; each entry must match regex pattern `^[^@\s]+@[^@\s]+\.[^@\s]+$` (rejects bare `@`, missing domain, missing TLD) |
| `assignment_groups` | Non-empty list |
| `statuses` | Non-empty list; each value must be in: `New`, `Open`, `In Progress`, `On Hold`, `Resolved`, `Closed` |
| `cron_expression` | Must be a valid 5-field cron string (parseable by APScheduler's `CronTrigger.from_crontab`) |

---

## 2. `db/aims_meta_db.py` — AIMSMetaDB

### 2.1 Connection Pattern

All methods use a context-manager (`get_connection`) that opens a connection, yields it, and closes it in `finally`. Connections are short-lived per-operation — no connection pool in v1.

`RealDictCursor` is used for all `SELECT` queries so rows are returned as dicts keyed by column name.

### 2.2 Method: `get_all_enabled_jobs() → list[dict]`

**Purpose:** Called once at startup to load all jobs for registration.

**SQL:**
```sql
SELECT id, job_name, job_type, cron_expression, enabled, config_context
FROM aims_meta.qrg_job_configs
WHERE enabled = TRUE;
```

**Returns:** List of dicts, one per enabled row.

**Error handling:** Raises `psycopg2.Error` on failure — propagates to `main.py` which calls `sys.exit(1)`.

---

### 2.3 Method: `get_job_by_id(job_id: int) → dict | None`

**Purpose:** Called at each job fire to get the latest config (captures post-startup DB changes).

**SQL:**
```sql
SELECT id, job_name, job_type, cron_expression, enabled, config_context
FROM aims_meta.qrg_job_configs
WHERE id = %s;
```

**Returns:** Single dict or `None` if not found.

**Error handling:** Raises `psycopg2.Error`; job executor catches and aborts the run.

---

### 2.4 Method: `update_run_timestamps(job_id: int, last_run_at: datetime, next_run_at: datetime)`

**Purpose:** Persists run state after each job execution.

**SQL:**
```sql
UPDATE aims_meta.qrg_job_configs
SET last_run_at = %s,
    next_run_at = %s,
    updated_at  = NOW()
WHERE id = %s;
```

**Error handling:** Raises `psycopg2.Error` — propagates to `qrg_job._update_timestamps`, which is the single handling point for this path.

---

### 2.5 Method: `insert_job_run(job_id, config_id, status, scheduled_at, started_at, completed_at, payload, error_message)`

**Purpose:** Writes one row to `aims_meta.qrg_cron_jobs` after each job execution to provide an immutable run audit trail.

**SQL:**
```sql
INSERT INTO aims_meta.qrg_cron_jobs (
    job_id, config_id, status,
    scheduled_at, started_at, completed_at,
    retry_count, payload, error_message,
    created_by, created_at
) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW());
```

**Parameters:**

| Parameter | Type | Value |
|-----------|------|-------|
| `job_id` | `str` | `config.job_name` |
| `config_id` | `int` | `config.id` |
| `status` | `str` | `"COMPLETED"`, `"EMAIL_FAILED"`, or `"FAILED"` |
| `scheduled_at` | `datetime` (naive) | Most recent past scheduled time via `croniter.get_prev()` |
| `started_at` | `datetime` (UTC-aware) | `run_time` captured at job entry |
| `completed_at` | `datetime` (UTC-aware) | Captured immediately after email send |
| `retry_count` | `int` | Always `0` in v1 |
| `payload` | `str` (JSON) | `json.dumps({total_groups, successful_groups, failed_groups, total_records})` |
| `error_message` | `str \| None` | Joined `group: error` strings; `None` when no failures |
| `created_by` | `str` | `"system"` |

**Error handling:** Logs `JOB_RUN_LOG_FAILED` and swallows exception — audit log failure must not affect any prior step.

---

## 3. `scheduler/loader.py` — register_jobs

### 3.1 Function Signature

`register_jobs(scheduler: BlockingScheduler, db: AIMSMetaDB) → int`

Returns the number of successfully registered jobs.

### 3.2 Logic

```
1. rows = db.get_all_enabled_jobs()
2. If rows is empty: log warning, return 0

3. count = 0
   For each row:
     try:
       config = JobConfig.from_db_row(row)
       trigger = CronTrigger.from_crontab(config.cron_expression)
       scheduler.add_job(
           func             = qrg_job.execute,
           trigger          = trigger,
           args             = [config.id],
           id               = config.job_name,
           name             = config.job_name,
           replace_existing = True,
           misfire_grace_time = _MISFIRE_GRACE_SECONDS
       )
       # After registration, scheduler.get_job(name) is called — if the job already
       # existed (due to replace_existing=True), a WARNING is logged:
       # "event=JOB_DUPLICATE job={name} — already registered, replaced"
       next_run = croniter(config.cron_expression, datetime.now(utc)).get_next(datetime)
       log: "Registered job={name} cron={expr} — next run at {next_run}"
       count += 1
     except ValueError as e:
       log warning: "Skipping job={name} — invalid config: {e}"
     except Exception as e:
       log error: "Failed to register job={name}: {e}"

4. log: "Registered {count} / {total} jobs"
5. return count
```

> **Note:** `scheduler.get_job(name).next_run_time` returns `None` before `scheduler.start()` is called. `croniter` is used instead to compute and log the next fire time at registration.

---

## 4. `clients/qc_api_client.py` — QCApiClient

### 4.1 Configuration

| Env Var | Purpose | Default |
|---------|---------|---------|
| `QC_API_BASE_URL` | API root URL | — (required) |
| `QC_API_TIMEOUT` | Request timeout (seconds) | `60` |

SSL verification is disabled globally for this client (`verify=False`). `urllib3.InsecureRequestWarning` is suppressed at module load time.

### 4.2 Method: `call(assignment_group: str, state: str) → tuple[list[dict], int, int]`

Returns `(rows, success_count, total)` where `success_count` and `total` are the API-level ticket counts.

**Payload:**
```json
{
  "assignment_group": "<assignment_group>",
  "state": "<state>"
}
```

**HTTP call:**
- Method: `POST`
- Headers: `Content-Type: application/json`
- Timeout: `QC_API_TIMEOUT` seconds
- SSL: `verify=False`

**Response handling:**

| Scenario | Action |
|----------|--------|
| HTTP 2xx, valid JSON object with `results` key | Extract and flatten via `_flatten()`; return `(rows, success_count, total)` |
| HTTP 2xx, missing `results` key or wrong shape | Raise `ApiCallError("Unexpected response shape...")` |
| HTTP non-2xx | Raise `ApiCallError("HTTP {status_code}...")` |
| Request timeout | Raise `ApiCallError("Request timed out...")` |
| JSON decode failure | Raise `ApiCallError("Unexpected response shape...")` |
| Connection error | Raise `ApiCallError("Connection error...")` |
| Empty/None `assignment_group` or `state` | Raise `ValueError` before making the request |

`ApiCallError` is a project-specific exception class defined in the same module. All `ApiCallError` exceptions are caught by the job executor, logged, and the pair is skipped.

### 4.3 Method: `_flatten(data: dict, assignment_group: str, state: str) → list[dict]`

Converts the nested API response into a flat list — one dict per check result per ticket. Tickets whose eval `status != "Success"` are skipped (warning logged).

**Input structure:**
```
data.results[]                    ← one entry per ticket
  .ticket_number
  .ticket_url
  .assignment_group
  .state                          ← ticket's ServiceNow state
  .status                         ← eval-level: Success / Failure
  .summary { Passed, Failed, NA, "Passed with warnings", Total }
  .grading {
      "Obtained Score",
      "Maximum Score",
      "Quality Percentage",
      "Grade",
      "Remarks"
  }
  .results[]                      ← one entry per quality check
      .identifier
      .check_name
      .status                     ← check-level: PASS / FAIL / NA
      .message
      .is_mandatory
      .details { fix, priority, created_on, resolved_at }
```

**Output per row (base fields repeated on every check row for the same ticket):**

| Field | Source |
|-------|--------|
| `ticket_number` | ticket `.ticket_number` |
| `ticket_url` | ticket `.ticket_url` |
| `assignment_group` | ticket `.assignment_group` (fallback: call parameter) |
| `state` | ticket `.state` |
| `summary_passed` | ticket `.summary.Passed` |
| `summary_failed` | ticket `.summary.Failed` |
| `summary_na` | ticket `.summary.NA` |
| `summary_warnings` | ticket `.summary."Passed with warnings"` |
| `summary_total` | ticket `.summary.Total` |
| `obtained_score` | ticket `.grading."Obtained Score"` |
| `max_score` | ticket `.grading."Maximum Score"` |
| `quality_pct` | ticket `.grading."Quality Percentage"` |
| `grade` | ticket `.grading."Grade"` |
| `remarks` | ticket `.grading."Remarks"` |
| `identifier` | check result |
| `check_name` | check result |
| `check_status` | check result `.status` (`PASS` / `FAIL` / `NA`) |
| `is_mandatory` | check result |
| `message` | check result |
| `fix` | check result `.details.fix` (default `"NA"`) |
| `priority` | check result `.details.priority` (default `"NA"`) |
| `created_on` | check result `.details.created_on` (default `"NA"`) |
| `resolved_at` | check result `.details.resolved_at` (default `"NA"`) |

Empty results (`data["results"] == []`) return an empty list — the job executor handles this as a no-data run.

---

## 5. `builders/report_builder.py` — build

### 5.1 Function Signature

`build(records: list[dict]) → bytes | None`

Returns in-memory `.xlsx` bytes, or `None` if `records` is empty.

The workbook has three sheets in this order: **Pivot** (active on open), **Summary**, **Details**.

Before writing any sheet, the function pre-computes:
- `pair_anchor`: `(assignment_group, state)` → first Details row for that combination
- `group_anchor`: `assignment_group` → first Details row for that group
- `incident_status`: `ticket_number` → `"Failure"` if `summary_failed > 0`, else `"Success"`

### 5.2 Pivot Sheet Logic

Headers: `["Assignment Group", "State", "PASS", "FAIL", "NA", "Total"]`

```
1. Aggregate records by (assignment_group, state):
     agg[(group, state)] = { "PASS": count, "FAIL": count, "NA": count }
2. Sort keys alphabetically
3. Write header row
4. For each (group, state) in sorted order:
     a. If the group changed since the last row, emit a Subtotal row for the prior group
     b. Append a data row: [group, state, PASS, FAIL, NA, PASS+FAIL+NA]
     c. Set hyperlinks on col 1 & 2 → #Details!A{pair_anchor[(group,state)]}
     d. Apply green fill to PASS cell if > 0; red fill to FAIL cell if > 0; grey fill to NA cell if > 0
5. After last key: emit final Subtotal row
6. Emit Grand Total row with hyperlink → #Details!A2
7. Freeze row 1; auto-size columns
```

**Hyperlink fonts:**

| Row type | Font |
|----------|------|
| Data row label | Blue underline (`_LINK_FONT`) |
| Subtotal label | Bold blue underline (`_SUBTOTAL_LINK`) |
| Grand Total label | Bold white underline on dark-blue fill (`_GRANDTOT_LINK`) |

### 5.3 Summary Sheet Logic

Headers: `["Ticket Number", "Assignment Group", "State", "QC Status", "Grade", "Quality %", "Score", "Remarks", "Total Checks", "Passed", "Failed", "NA", "Failed Checks"]`

```
1. Group records by ticket_number (preserve insertion order)
2. For each ticket group:
     - Collect: ticket_number, ticket_url, assignment_group, state, ticket_status
                grade, quality_pct, obtained_score, max_score, remarks
                summary_total, summary_passed, summary_failed, summary_na
     - Collect failed_checks = [check_name or identifier for r if check_status == "FAIL"]
3. Write header row (dark blue background, white bold text)
4. For each ticket: append one row
     - Hyperlink Ticket Number cell to ticket_url (if present)
     - Colour QC Status cell: green if Success, red if Failure
     - Colour Grade cell: green (A/B), yellow (C), red (D/F)
     - Colour Failed count cell red if > 0
5. Freeze row 1; auto-size columns (max width 60)
```

### 5.4 Details Sheet Logic

Headers: `["Ticket Number", "Assignment Group", "State", "Check Name", "Check Status", "Mandatory", "Message", "Fix", "Priority", "Created On", "Resolved At"]`

```
1. Write header row (same styling as Summary)
2. For each record: append one row with all 11 columns
     - Colour Check Status cell: green if PASS, red if FAIL, grey if NA
3. Freeze row 1; auto-size columns (max width 60)
```

### 5.5 Colour Scheme

| Status / Context | Fill | Hex |
|-----------------|------|-----|
| `PASS` / `Success` | Green | `#C6EFCE` |
| `FAIL` / `Failure` | Red | `#FFC7CE` |
| `NA` | Grey | `#EDEDED` |
| Grade A or B | Green | `#C6EFCE` |
| Grade C | Yellow | `#FFEB9C` |
| Grade D or F | Red | `#FFC7CE` |
| Subtotal row | Light blue | `#D9E1F2` |
| Header / Grand Total row | Dark blue | `#2F5496` (white text) |

### 5.6 Edge Cases

| Case | Handling |
|------|----------|
| Records list is empty | Returns `None` — caller sends no-data email |
| Ticket has no FAIL checks | `Failed Checks` column is empty string |
| `details` field missing a key | Defaults to `"NA"` via `dict.get()` |
| `ticket_url` is absent or empty | Ticket Number cell is plain text (no hyperlink) |
| `quality_pct` is `None` | Quality % cell is empty string |
| `obtained_score` or `max_score` is `None` | Score cell is empty string |

---

## 6. `notifications/email_sender.py`

### 6.1 `validate_config() → None`

Called at startup by `main.py`. Checks that `SMTP_HOST` and `SMTP_SENDER` env vars are set and non-empty. Raises `EnvironmentError` listing missing variables. Service exits with code 1 if this raises.

### 6.2 `send_email(receivers, subject, body, html_body=None, attachment_bytes=None, attachment_filename=None) → None`

Unified send function. If both `attachment_bytes` and `attachment_filename` are provided, attaches the file as `application/vnd.openxmlformats-officedocument.spreadsheetml.sheet`. Delegates to `_build_message` and `_send`.

### 6.3 `send_email_with_attachment(receivers, subject, body, attachment_bytes, attachment_filename, html_body=None) → None`

Thin wrapper around `send_email` with required attachment parameters. Kept for call-site clarity.

### 6.4 Private helpers

**`_build_message(receivers, subject, body, html_body) → EmailMessage`** — creates the `EmailMessage`, sets Subject/From/To headers, sets plain body, and adds HTML alternative if provided.

**`_send(msg, receivers, attachment=None) → None`** — opens the SMTP connection, calls `starttls()`, calls `send_message(msg)`, logs `EMAIL_SENT`. On any exception: logs `EMAIL_FAILED` and re-raises.

---

## 7. `jobs/qrg_job.py` — execute

### 7.1 Function Signature

`execute(job_id: int)`

Called by APScheduler; `job_id` is passed as an arg at registration time. Creates fresh `AIMSMetaDB` and `QCApiClient` instances on each call.

### 7.2 Email Content Specification

**Subject variants:**
```
QRG Quality Report — {job_name} — {YYYY-MM-DD HH:MM} UTC            ← normal
QRG Quality Report — {job_name} — {YYYY-MM-DD HH:MM} UTC [NO DATA]  ← no records after filter
QRG Quality Report — {job_name} — {YYYY-MM-DD HH:MM} UTC [PARTIAL]  ← some groups failed
```

**Body (plain text, with data):**
```
QRG Quality Check Report — {job_name}
Run Time    : {YYYY-MM-DD HH:MM:SS} UTC
Groups      : {successful} / {total} fetched [{N} failed]
Tickets     : {total_tickets} reviewed — {passed} passed, {failed} failed ({pass_rate}% pass rate)
Avg Quality : {avg_quality}%
Grades      : A:{n}  B:{n}  C:{n}  D:{n}  F:{n}

Assignment Group                         PASS   FAIL   Total  Avg Quality
---------------------------------------- ------ ------ ------- ------------
{group}                                  {p}    {f}    {t}    {q}%
GRAND TOTAL                              {p}    {f}    {t}    {q}%

[If failed_groups:]
Groups not fetched (API error):
  - {group}: {error}

See the attached Excel file for full ticket-level details
(Pivot, Summary, and Details sheets).
```

**Body (no data):**
```
QRG Quality Check Report — {job_name}
...
All API calls failed — no report was generated.
Please check QC API availability and review the application logs.
```

The HTML body mirrors the plain text but uses styled tiles (Tickets Reviewed, Passed, Failed, Pass Rate), a quality score tile, grade distribution pills, and a per-group results table.

**Attachment filename:**
```
{job_name}_{YYYY-MM-DD}_{HHMM}.xlsx
```

Example: `QRG_CRON_001_2026-07-20_0505.xlsx`

### 7.3 `_log_job_run` Helper

**Signature:** `_log_job_run(db, config, started_at, completed_at, all_records, pairs, failed_pairs, email_ok) → None`

Called after `_update_timestamps`. Derives run status, builds the payload dict and error string, computes `scheduled_at`, then calls `db.insert_job_run`.

**Status derivation:**

| Condition | `status` value |
|-----------|---------------|
| `len(failed_pairs) < len(pairs)` (≥1 succeeded) AND `email_ok is True` | `"COMPLETED"` |
| `len(failed_pairs) < len(pairs)` (≥1 succeeded) AND `email_ok is False` | `"EMAIL_FAILED"` |
| `len(failed_pairs) == len(pairs)` (all failed) | `"FAILED"` |

**Payload dict written to DB:**
```json
{
  "total_groups":      <int>,
  "successful_groups": <int>,
  "failed_groups":     [{"group": "..."}],
  "total_records":     <int>
}
```

**`scheduled_at` computation:**
```python
croniter(config.cron_expression, started_at).get_prev(datetime)
```
Returns the most recent scheduled fire time preceding `started_at`.

**Error handling:** Any exception from `db.insert_job_run` is swallowed inside that method — `_log_job_run` itself does not catch. Audit log failure never blocks the caller.

---

## 8. Logging Schema

Every significant event logs structured key=value fields:

| Field | Description |
|-------|-------------|
| `event` | `JOB_START`, `JOB_SKIPPED`, `JOB_COMPLETE`, `API_CALL`, `API_SUCCESS`, `API_FAILURE`, `API_RESPONSE`, `STATE_FILTER`, `EMAIL_SENT`, `EMAIL_FAILED`, `DB_UPDATED`, `DB_UPDATE_FAILED`, `JOB_ERROR`, `JOB_RUN_LOGGED`, `JOB_RUN_LOG_FAILED`, `TICKET_SKIPPED` |
| `job_id` | Integer job ID from DB |
| `job_name` | String job name |
| `assignment_group` | Group name — for per-group API events |
| `records` | Count of flat rows returned — for `API_SUCCESS` |
| `success` | API-level success ticket count — for `API_SUCCESS` |
| `total` | API-level total ticket count — for `API_SUCCESS` |
| `allowed` | Sorted list of allowed states — for `STATE_FILTER` |
| `before` / `after` | Record counts before and after state filter — for `STATE_FILTER` |
| `error` | Error message — for failures |
| `timestamp` | ISO 8601 UTC (from logging formatter) |

**`JOB_SKIPPED`** — logged when `config.enabled` is `False` at execution time; causes an early exit from `execute()` before any API calls are made.

---

## 9. DB Schema Reference

**Table:** `aims_meta.qrg_job_configs`

| Column | Type | Notes |
|--------|------|-------|
| `id` | integer | Primary key |
| `job_name` | varchar | Unique job identifier |
| `job_type` | varchar | Always `"scheduled"` |
| `cron_expression` | varchar | Standard 5-field cron |
| `enabled` | boolean | `TRUE` = active |
| `config_context` | jsonb | `{ recipients, assignment_group, statuses }` |
| `last_run_at` | timestamp | Updated after each run |
| `next_run_at` | timestamp | Updated after each run via `croniter` |
| `created_by` | varchar | Audit field |
| `created_at` | timestamp | Audit field |
| `updated_by` | varchar | Audit field |
| `updated_at` | timestamp | Updated by `update_run_timestamps` |

**`config_context` schema:**
```json
{
  "recipients":       ["user@domain.com"],
  "assignment_group": ["GBL-ELSP", "GBL-ELSP L2"],
  "statuses":         ["New", "Open", "In Progress", "On Hold", "Resolved", "Closed"]
}
```

> **Migration note:** Early data contained a `"recepients"` key (typo). Corrected in DB using:
> ```sql
> UPDATE aims_meta.qrg_job_configs
> SET config_context = config_context - 'recepients'
> WHERE config_context ? 'recepients';
> ```

---

**Table:** `aims_meta.qrg_cron_jobs`

| Column | Type | Notes |
|--------|------|-------|
| `id` | integer | Primary key (serial) |
| `job_id` | varchar | `config.job_name` — human-readable job identifier |
| `config_id` | integer | FK to `qrg_job_configs.id` |
| `status` | varchar | `"COMPLETED"` or `"FAILED"` |
| `scheduled_at` | timestamp | Most recent scheduled fire time (naive, from `croniter.get_prev()`) |
| `started_at` | timestamp | UTC time captured at job entry |
| `completed_at` | timestamp | UTC time captured after email send |
| `retry_count` | integer | Always `0` in v1; reserved for future retry support |
| `payload` | jsonb | `{ total_groups, successful_groups, failed_groups[], total_records }` |
| `error_message` | text \| null | Joined `group: error` strings; `NULL` when all groups succeeded |
| `created_by` | varchar | Always `"system"` |
| `created_at` | timestamp | Set to `NOW()` at insert |
