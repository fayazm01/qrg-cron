# High Level Design (HLD)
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
| 1.1 | `csv_builder.py` replaced by `report_builder.py`; next-run-time computation moved from APScheduler (pre-start unavailable) to `croniter`; API client updated to flatten nested response |
| 1.2 | Run audit logging added: `insert_job_run` on `AIMSMetaDB`; `_log_job_run` helper in job executor writes one row to `aims_meta.qrg_cron_jobs` after each run; Pivot sheet with hyperlink drill-down added to report |
| 1.3 | Job executor changed from Cartesian product (group×status) fan-out to per-group API calls with post-call state filter; grading and quality scoring added to report; NA check status added; email body enriched with pass rate, grade distribution, and quality stats; audit status values changed to `COMPLETED`/`FAILED` |
| 1.4 | `constants.py` added to module structure; `call()` signature updated to include `state`; post-call state filter removed (state sent to API); `ApiCallError` introduced; `validate_config()` at startup; `RunStats` dataclass; three audit statuses (`COMPLETED`/`EMAIL_FAILED`/`FAILED`); `tests/` directory added |

---

## 1. Module Structure

```
QRG-cron/
├── main.py                    Entry point — initialises logging, starts APScheduler
├── constants.py               Shared string/colour constants imported by multiple modules
├── scheduler/
│   └── loader.py              Reads DB, builds JobConfig objects, registers APScheduler jobs
├── jobs/
│   └── qrg_job.py             Job executor — orchestrates one complete run
├── clients/
│   └── qc_api_client.py       HTTP client — POSTs to QC API, flattens nested response
├── builders/
│   └── report_builder.py      Builds three-sheet Excel report (Pivot + Summary + Details) in memory
├── notifications/
│   └── email_sender.py        SMTP email sender with .xlsx attachment support
├── db/
│   └── aims_meta_db.py        DB handler — AIMSMetaDB class with psycopg2
├── models/
│   └── job_config.py          Dataclass representing a parsed, validated job configuration
├── utils/
│   └── logger.py              Logging configuration and setup
└── tests/
    ├── test_flatten.py
    ├── test_report_builder.py
    ├── test_job_config.py
    ├── test_email_sender.py
    ├── test_run_stats.py
    └── pytest.ini
```

---

## 2. Module Responsibilities

| Module | Responsibility |
|--------|----------------|
| `main.py` | Bootstrap: load env, init logging, validate SMTP config, instantiate scheduler, call `loader.py`, start scheduler |
| `constants.py` | Central definitions for `PASS`/`FAIL`/`NA`/`SUCCESS`/`FAILURE` strings, hex colour values, `GRADE_COLOUR` and `GRADE_LABELS` maps |
| `scheduler/loader.py` | Query all enabled jobs; parse into `JobConfig`; register with APScheduler; log next run via `croniter` |
| `jobs/qrg_job.py` | Orchestrate a run: fetch config → fan out API calls → build Excel report → send email → update DB |
| `clients/qc_api_client.py` | Construct payload; POST (SSL disabled); parse and flatten nested API response to flat records |
| `builders/report_builder.py` | Accept flat records; produce three-sheet `.xlsx` (Pivot + Summary + Details) in memory with formatting and hyperlink drill-down |
| `notifications/email_sender.py` | Send plain email or email with `.xlsx` attachment via SMTP/STARTTLS; validate SMTP config at startup |
| `db/aims_meta_db.py` | All PostgreSQL operations: read configs, update run timestamps, log run audit rows |
| `models/job_config.py` | Typed dataclass; validates `config_context` fields on construction |
| `utils/logger.py` | Configure root logger (format, level, handlers) |

---

## 3. Startup Sequence

```
main.py
  │
  ├─ 1. configure_logging()
  ├─ 2. Instantiate BlockingScheduler
  │
  └─ 3. Call loader.register_jobs(scheduler, db)
          │
          ├─ db.get_all_enabled_jobs()  → list of raw DB rows
          │
          ├─ For each row:
          │     ├─ JobConfig.from_db_row(row)   [parse + validate]
          │     │     └─ [INVALID] → log warning, skip
          │     ├─ scheduler.add_job(
          │     │       func    = qrg_job.execute,
          │     │       trigger = CronTrigger.from_crontab(job.cron_expression),
          │     │       args    = [job.id],
          │     │       id      = job.job_name,
          │     │       misfire_grace_time = 60
          │     │     )
          │     └─ next_run = croniter(cron_expression, now).get_next()
          │        log: "Registered {job_name} cron={expr} — next run at {next_run}"
          │
          └─ log: "Registered N / M jobs"
  │
  └─ 4. scheduler.start()   [blocking — process stays alive]
         └─ [KeyboardInterrupt / SystemExit] → log "Service stopped", exit cleanly
```

> **Design note:** `next_run_time` on an APScheduler `Job` object is `None` before `scheduler.start()` is called. The next fire time is therefore computed independently using `croniter` at registration time.

---

## 4. Job Execution Sequence

```
qrg_job.execute(job_id)
  │
  ├─ 1. db.get_job_by_id(job_id)       → latest raw config from DB
  ├─ 2. JobConfig.from_db_row(row)      → typed config object
  │     if not config.enabled: log JOB_SKIPPED and return  (early exit if disabled in DB)
  │
  ├─ 3. pairs = [(g, s) for g in config.assignment_groups for s in config.statuses]
  │     # Cartesian product — each (group, state) pair gets one API call
  │
  ├─ 4. all_records = []
  │     failed_pairs = []
  │
  │     for (group, state) in pairs:
  │       try:
  │         records, success_count, total = api_client.call(group, state)
  │         # Both group and state sent directly to API — no post-call filtering needed
  │         all_records.extend(records)
  │         log API_SUCCESS (group, state, len(records), success_count, total)
  │       except Exception as e:
  │         log API_FAILURE (group, state, str(e))
  │         failed_pairs.append((group, state, str(e)))
  │
  ├─ 5. report_bytes = report_builder.build(all_records)
  │     # returns in-memory .xlsx bytes, or None if records is empty
  │
  ├─ 6. Build email subject (+ [NO DATA] or [PARTIAL] suffix if applicable),
  │     body (plain + HTML with quality stats, grades, pass rate), filename
  │
  ├─ 7. email_sender.send_email(
  │         receivers           = config.recipients,
  │         subject             = subject,
  │         body                = body_plain,
  │         html_body           = body_html,
  │         attachment_bytes    = report_bytes,               # None if no data
  │         attachment_filename = filename if report_bytes else None,
  │       )
  │
  ├─ 8. completed_at = datetime.now(utc)
  │     db.update_run_timestamps(job_id, last_run_at=run_time, next_run_at=next_run)
  │
  ├─ 9. _log_job_run(db, config, started_at, completed_at, all_records, pairs, failed_pairs, email_ok)
  │     # Determines status:
  │     #   "COMPLETED"    — ≥1 pair succeeded AND email_ok is True
  │     #   "EMAIL_FAILED" — ≥1 pair succeeded AND email_ok is False
  │     #   "FAILED"       — all pairs failed
  │     # Builds payload dict + error_message string
  │     # Computes scheduled_at via croniter.get_prev()
  │     # db.insert_job_run(...) → INSERT INTO aims_meta.qrg_cron_jobs
  │
  └─ 10. log JOB_COMPLETE (job_name, total_records, failed_pairs count)
```

---

## 5. Key Design Decisions

| Decision | Rationale |
|----------|-----------|
| Re-read config from DB at fire time | Ensures any DB updates (new groups, changed statuses, new recipients) are reflected on the next run without restarting the service |
| In-memory report via `io.BytesIO` | No disk I/O, no temp-file cleanup, no file-permission issues |
| APScheduler `BlockingScheduler` | Keeps all scheduling inside the Python process; removes OS-level cron dependency |
| `croniter` for next-run computation | APScheduler's `job.next_run_time` is `None` before `scheduler.start()` — using `croniter` avoids the ordering constraint |
| Three-sheet Excel report | Pivot sheet gives a fast group/status/QC-status breakdown with hyperlink drill-down; Summary sheet gives leads a per-incident overview; Details sheet provides the full check audit trail |
| Pivot hyperlink drill-down | Clicking a label cell in the Pivot sheet navigates directly to the matching rows in Details — no manual filtering needed |
| Run audit logging | Every run writes one row to `aims_meta.qrg_cron_jobs` with status, timing, payload, and error detail — provides an immutable audit trail without requiring log file access |
| One email per run | Avoids flooding recipients; provides a single, coherent report regardless of how many pairs are configured |
| Per-group API call with post-filter | The API returns all tickets for a group; `config.statuses` is applied as a post-call filter. This is simpler than the Cartesian product approach and avoids redundant API calls when the same ticket appears in multiple states |
| Flatten in API client | Decouples response parsing from report building; `report_builder` only needs a flat list of dicts |
| Grading and quality scoring | API response includes per-ticket grading (Grade A–F, quality %, score). These are surfaced in the Summary sheet and in the email body as an aggregate stat |
| Skip-and-continue on API failure | Maximises report completeness; partial data is more useful than no data |
| SSL verification disabled | Internal API uses a self-signed certificate; not suitable for production public endpoints |

---

## 6. Inter-Module Dependency Map

```
main.py
  └─► loader.py         (uses: AIMSMetaDB, JobConfig, APScheduler, croniter)
  └─► qrg_job.py        (uses: AIMSMetaDB, QCApiClient, report_builder, email_sender, JobConfig, croniter)

qrg_job.py
  └─► qc_api_client.py
  └─► report_builder.py
  └─► email_sender.py
  └─► aims_meta_db.py

loader.py
  └─► aims_meta_db.py
  └─► job_config.py

qc_api_client.py    (no internal dependencies)
report_builder.py   (no internal dependencies)
email_sender.py     (no internal dependencies)
aims_meta_db.py     (no internal dependencies)
job_config.py       (no internal dependencies)
```

---

## 7. Reuse of Existing Code

| Existing Component | Reuse Strategy |
|--------------------|----------------|
| `AIMSMetaDB` class | Extended with 4 new methods: `get_all_enabled_jobs`, `get_job_by_id`, `update_run_timestamps`, `insert_job_run` |
| `send_email` function | Extended with `send_email_with_attachment`; MIME type updated to `.xlsx` |
| `DB_CONFIG` from env vars | Unchanged |
| `dotenv` loading pattern | Unchanged |
| `logging` setup | Centralised in `utils/logger.py`; existing pattern preserved |
