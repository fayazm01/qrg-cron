# Non-Functional Requirements (NFR)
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
| 1.1 | NFR-P-001 timeout updated to 60s; NFR-P-004 and NFR-SC-002 corrected from CSV to Excel; NFR-M-004 updated to reference `report_builder`; NFR-S-005 extended to include `INSERT` on `qrg_cron_jobs` |
| 1.2 | NFR-R-003 extended to include SMTP startup validation; NFR-M-004 extended module list; NFR-M-006 added for test suite |

---

## 1. Reliability

| ID | Requirement | Rationale |
|----|-------------|-----------|
| NFR-R-001 | A failure in any single `(group, status)` API call must not abort the run; the system must process all remaining pairs | Maximises report completeness; partial data is more valuable than no data |
| NFR-R-002 | Recipients must always receive an email after a run, even if it contains no data | Stakeholders need to know the job ran, even if results were empty |
| NFR-R-003 | DB connection failure and SMTP misconfiguration at startup must surface immediately with a clear error; the service must not start silently without its config source | Silent start would produce no jobs and no alerts |
| NFR-R-004 | The scheduler must continue running and firing remaining jobs if one job execution raises an unhandled exception | APScheduler default behaviour — must be explicitly configured with `misfire_grace_time` and exception listeners |
| NFR-R-005 | `last_run_at` and `next_run_at` update failures must be logged but must not affect email delivery | Timestamp update is audit-only; report delivery is primary |

---

## 2. Performance

| ID | Requirement | Target |
|----|-------------|--------|
| NFR-P-001 | Each individual API call must have a configured timeout | 60 seconds per call (configurable via `QC_API_TIMEOUT`) |
| NFR-P-002 | A full job run must complete within an acceptable window relative to the configured schedule | Under 5 minutes for 6 pairs × 100 tickets |
| NFR-P-003 | API calls within a single run are made sequentially (not in parallel) in v1 | Prevents API overload; sufficient for current volume |
| NFR-P-004 | Excel report generation must be in-memory | No disk I/O bottleneck; handles up to 500 records without memory issues |
| NFR-P-005 | The service must not degrade when multiple jobs fire simultaneously | APScheduler handles concurrent job execution; DB connections are short-lived per operation |

---

## 3. Observability

| ID | Requirement |
|----|-------------|
| NFR-O-001 | Every job run must log: start time, each pair result (success/failure), total records, end time |
| NFR-O-002 | Every API call failure must log: `(group, status)`, error type, error message, HTTP status code if applicable |
| NFR-O-003 | Scheduler registration must log each job name and its next computed fire time |
| NFR-O-004 | Log entries must include `job_id` and `job_name` for all run-scoped events |
| NFR-O-005 | Log output must be structured (key=value or JSON) to support ingestion by a log aggregator |
| NFR-O-006 | `last_run_at` and `next_run_at` in the DB serve as a lightweight operational audit trail visible without log access |

---

## 4. Maintainability

| ID | Requirement |
|----|-------------|
| NFR-M-001 | Adding a new scheduled job must require only a DB row insert — no code change, no restart required at runtime is desirable (restart required in v1) |
| NFR-M-002 | Changing a job's schedule, groups, statuses, or recipients requires only a DB update; the change is picked up on the next service restart |
| NFR-M-003 | All external connection parameters (DB, SMTP, API URL, timeout) must be externalised via environment variables — no hardcoded values |
| NFR-M-004 | Each module (`qc_api_client`, `report_builder`, `email_sender`, `job_config`, `aims_meta_db`) must be independently testable with no dependency on a live external service |
| NFR-M-005 | The codebase must follow a consistent structure matching the module layout defined in the HLD |
| NFR-M-006 | A pytest test suite must exist covering: `_flatten`, `build`, `from_db_row`, `send_email`, and `_compute_run_stats`; all tests must pass |
| NFR-M-005 | The codebase must follow a consistent structure matching the module layout defined in the HLD |

---

## 5. Security

| ID | Requirement |
|----|-------------|
| NFR-S-001 | No credentials (DB password, SMTP credentials, API keys) may be hardcoded; all must be sourced from `.env` or a secrets manager |
| NFR-S-002 | API calls to the Quality Check API must be made over HTTPS |
| NFR-S-003 | Email recipients are sourced exclusively from `config_context` in the DB; no recipient injection is possible at runtime |
| NFR-S-004 | The `.env` file must never be committed to version control |
| NFR-S-005 | DB credentials must have the minimum required permissions: `SELECT` and `UPDATE` on `aims_meta.qrg_job_configs`; `INSERT` on `aims_meta.qrg_cron_jobs` |

---

## 6. Scalability

| ID | Requirement | Target / Limit |
|----|-------------|----------------|
| NFR-SC-001 | The system must support multiple concurrent enabled job configs | At least 20 simultaneously registered jobs |
| NFR-SC-002 | The report builder must handle large response payloads without memory issues | Up to 500 records per run |
| NFR-SC-003 | The architecture must accommodate future addition of `start_date` / `end_date` to `config_context` without structural change | Field already present in the API payload; activation requires only a `config_context` schema update |
| NFR-SC-004 | The architecture must accommodate future parallelisation of API calls within a run without module restructuring | The fan-out loop in `qrg_job.py` can be replaced with a thread pool or `asyncio` in v2 |

---

## 7. Availability

| ID | Requirement |
|----|-------------|
| NFR-A-001 | The service must be deployable as a long-running process managed by a process supervisor (e.g., systemd, Docker restart policy) |
| NFR-A-002 | If the process crashes and is restarted, it must re-register all enabled jobs correctly without manual intervention |
| NFR-A-003 | A missed job fire (due to process downtime) must be handled gracefully — APScheduler must be configured to discard misfired jobs rather than run them all at once on restart |

---

## 8. Compliance & Auditability

| ID | Requirement |
|----|-------------|
| NFR-C-001 | All job executions must be traceable via application logs with a minimum retention of 30 days |
| NFR-C-002 | `created_by`, `created_at`, `updated_by`, `updated_at` fields in `qrg_job_configs` must be maintained for configuration change auditing |
| NFR-C-003 | The system must not store or log recipient email content beyond the addresses listed in `config_context` |
