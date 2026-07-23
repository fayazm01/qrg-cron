# Low Level Design (LLD)
## QRG Cron System

| Field | Value |
|-------|-------|
| Document Version | 1.0 |
| Date | 2026-07-20 |
| Status | Draft for Review |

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

**`JobConfig.from_db_row(row: tuple) → JobConfig`**

- Parses raw DB row tuple into typed fields.
- Parses `config_context` from JSON string.
- Calls `_validate()` before returning.
- Raises `ValueError` on any validation failure (caught by loader).

### 1.3 Validation Rules

| Field | Rule |
|-------|------|
| `recipients` | Non-empty list; each entry must contain `@` |
| `assignment_groups` | Non-empty list |
| `statuses` | Non-empty list; each value must be in: `New`, `Open`, `In Progress`, `On Hold`, `Resolved`, `Closed` |
| `cron_expression` | Must be a valid 5-field cron string (parseable by `CronTrigger.from_crontab`) |

---

## 2. `db/aims_meta_db.py` — AIMSMetaDB Extensions

### 2.1 New Method: `get_all_enabled_jobs() → list[dict]`

**Purpose:** Called once at startup to load all jobs for registration.

**SQL:**
```sql
SELECT
    id,
    job_name,
    job_type,
    cron_expression,
    enabled,
    config_context
FROM aims_meta.qrg_job_configs
WHERE enabled = TRUE;
```

**Returns:** List of dicts, one per row.

**Error handling:** Raises `psycopg2.Error` on failure (propagates to `main.py` which exits).

---

### 2.2 New Method: `get_job_by_id(job_id: int) → dict`

**Purpose:** Called at each job fire to get the latest config (captures post-startup DB changes).

**SQL:**
```sql
SELECT
    id,
    job_name,
    job_type,
    cron_expression,
    enabled,
    config_context
FROM aims_meta.qrg_job_configs
WHERE id = %s;
```

**Returns:** Single dict or `None` if not found.

**Error handling:** Raises `psycopg2.Error`; job executor catches and aborts the run.

---

### 2.3 New Method: `update_run_timestamps(job_id: int, last_run_at: datetime, next_run_at: datetime)`

**Purpose:** Persists run state after each job execution.

**SQL:**
```sql
UPDATE aims_meta.qrg_job_configs
SET
    last_run_at = %s,
    next_run_at = %s,
    updated_at  = NOW()
WHERE id = %s;
```

**Error handling:** Logs error and swallows exception (timestamp update failure must not break the run).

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
           func    = qrg_job.execute,
           trigger = trigger,
           args    = [config.id],
           id      = config.job_name,
           name    = config.job_name,
           replace_existing = True
       )
       log: "Registered {config.job_name} | next: {scheduler.get_job(config.job_name).next_run_time}"
       count += 1
     except ValueError as e:
       log warning: "Skipping job {row['job_name']} — invalid config: {e}"
     except Exception as e:
       log error: "Failed to register job {row['job_name']}: {e}"

4. return count
```

---

## 4. `clients/qc_api_client.py` — QCApiClient

### 4.1 Configuration

Sourced from environment variables at instantiation:

| Env Var | Purpose | Default |
|---------|---------|---------|
| `QC_API_BASE_URL` | API root URL | — (required) |
| `QC_API_TIMEOUT` | Request timeout (seconds) | `30` |

### 4.2 Method: `call(assignment_group: str, status: str) → list[dict]`

**Payload constructed:**

```json
{
  "incident_numbers": [],
  "assignment_group": "<assignment_group>",
  "start_date": null,
  "end_date": null,
  "state": "<status>",
  "created_by": "system",
  "requestor_email": null
}
```

**HTTP call:**
- Method: `POST`
- URL: `{QC_API_BASE_URL}/` (exact endpoint to be confirmed)
- Headers: `Content-Type: application/json`
- Timeout: `QC_API_TIMEOUT` seconds

**Response handling:**

| Scenario | Action |
|----------|--------|
| HTTP 2xx, valid JSON array | Return parsed list |
| HTTP 2xx, non-array JSON | Raise `ValueError` with response body |
| HTTP non-2xx | Raise `RuntimeError` with status code and body |
| Request timeout | Raise `TimeoutError` |
| JSON decode failure | Raise `ValueError` with raw response text |
| Connection error | Raise `ConnectionError` |

**Caller (job executor) catches all exceptions**, logs them, and continues to the next pair.

---

## 5. `builders/csv_builder.py` — build

### 5.1 Function Signature

`build(records: list[dict]) → bytes | None`

### 5.2 Logic

```
1. If records is empty → return None

2. Derive headers:
   headers = ordered union of all keys across all records
   (First record's keys first; add any missing keys from subsequent records)

3. Write CSV to io.StringIO:
   writer = csv.DictWriter(buffer, fieldnames=headers, extrasaction='ignore')
   writer.writeheader()
   for record in records:
       writer.writerow(record)   # missing keys → empty string (restval='')

4. Encode: return buffer.getvalue().encode('utf-8')
```

### 5.3 Edge Cases

| Case | Handling |
|------|----------|
| Records from different pairs have different keys | Union of all keys used; missing values → empty string |
| Single pair returns empty list | That pair contributes no rows; others still included |
| All records empty | Returns `None` (caller sends no-data email) |

---

## 6. `notifications/email_sender.py` — Extended

### 6.1 Existing Function (unchanged)

`send_email(receivers: list[str], subject: str, body: str)`

### 6.2 New Function: `send_email_with_attachment`

**Signature:**
`send_email_with_attachment(receivers: list[str], subject: str, body: str, attachment_bytes: bytes, attachment_filename: str)`

**Steps:**

```
1. Create EmailMessage
2. Set:
     msg['Subject'] = subject
     msg['From']    = os.getenv('SMTP_SENDER')
     msg['To']      = ','.join(receivers)
     msg.set_content(body)
3. Add attachment:
     msg.add_attachment(
         attachment_bytes,
         maintype = 'text',
         subtype  = 'csv',
         filename = attachment_filename
     )
4. Connect: smtplib.SMTP(SMTP_HOST, SMTP_PORT)
5. server.starttls()
6. server.send_message(msg)
7. Log: "Email with attachment sent to {receivers}"
8. On exception: log and raise
```

---

## 7. `jobs/qrg_job.py` — execute

### 7.1 Function Signature

`execute(job_id: int)`

Called by APScheduler; `job_id` is passed as an arg at registration time.

### 7.2 Email Content Specification

**Subject (with data):**
```
QRG Quality Report — {job_name} — {YYYY-MM-DD HH:MM} UTC
```

**Subject (no data):**
```
QRG Quality Report — {job_name} — {YYYY-MM-DD HH:MM} UTC [NO DATA]
```

**Body (with data):**
```
QRG Quality Check Report
Job:        {job_name}
Run Time:   {YYYY-MM-DD HH:MM:SS} UTC
Records:    {total_records}
Pairs Run:  {successful_pairs} / {total_pairs}

{If failed_pairs is non-empty:}
Skipped pairs (failed):
  - ({group}, {status}) — {error_message}
  - ...

Please review the attached CSV for full details.
```

**Body (no data):**
```
QRG Quality Check Report
Job:       {job_name}
Run Time:  {YYYY-MM-DD HH:MM:SS} UTC

All {total_pairs} API calls failed. No report was generated.
Please check the Quality Check API availability and review the application logs.

Failed pairs:
  - ({group}, {status}) — {error_message}
  - ...
```

**Attachment filename:**
```
{job_name}_{YYYY-MM-DD}_{HHMM}.csv
```

Example: `QRG_CRON_001_2026-07-20_0505.csv`

---

## 8. Logging Schema

Every significant event must log the following structured fields:

| Field | Description |
|-------|-------------|
| `timestamp` | ISO 8601 UTC |
| `level` | `INFO`, `WARNING`, `ERROR` |
| `job_id` | Integer job ID from DB |
| `job_name` | String job name |
| `pair` | `(assignment_group, status)` — for per-pair events |
| `records` | Count of records returned — for successful API calls |
| `error` | Error message — for failures |
| `event` | Short event type: `JOB_START`, `JOB_COMPLETE`, `API_SUCCESS`, `API_FAILURE`, `EMAIL_SENT`, `EMAIL_FAILED`, `DB_UPDATED` |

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
| `next_run_at` | timestamp | Updated after each run |
| `created_by` | varchar | Audit field |
| `created_at` | timestamp | Audit field |
| `updated_by` | varchar | Audit field |
| `updated_at` | timestamp | Updated by `update_run_timestamps` |

**Required `config_context` schema (v1):**
```json
{
  "recipients":       ["string"],
  "assignment_group": ["string"],
  "statuses":         ["string"]
}
```
