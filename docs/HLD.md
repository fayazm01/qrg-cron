# High Level Design (HLD)
## QRG Cron System

| Field | Value |
|-------|-------|
| Document Version | 1.0 |
| Date | 2026-07-20 |
| Status | Draft for Review |

---

## 1. Module Structure

```
qrg_cron/
├── main.py                    Entry point — initialises logging, starts APScheduler
├── scheduler/
│   └── loader.py              Reads DB, builds JobConfig objects, registers APScheduler jobs
├── jobs/
│   └── qrg_job.py             Job executor — orchestrates one complete run
├── clients/
│   └── qc_api_client.py       HTTP client for the Quality Check API
├── builders/
│   └── csv_builder.py         Merges API response records into an in-memory CSV
├── notifications/
│   └── email_sender.py        SMTP email sender (existing, extended with attachment support)
├── db/
│   └── aims_meta_db.py        DB handler — existing AIMSMetaDB class, extended
├── models/
│   └── job_config.py          Dataclass representing a parsed, validated job configuration
└── utils/
    └── logger.py              Logging configuration and setup
```

---

## 2. Module Responsibilities

| Module | Responsibility |
|--------|----------------|
| `main.py` | Bootstrap: load env, init logging, call `loader.py`, start scheduler |
| `scheduler/loader.py` | Query all enabled jobs; parse each into `JobConfig`; register with APScheduler |
| `jobs/qrg_job.py` | Orchestrate a run: fetch config → fan out API calls → build CSV → send email → update DB |
| `clients/qc_api_client.py` | Construct payload and execute one HTTP POST per `(group, status)` pair |
| `builders/csv_builder.py` | Accept list of dicts; return in-memory UTF-8 CSV bytes |
| `notifications/email_sender.py` | Send email with optional CSV attachment via SMTP |
| `db/aims_meta_db.py` | All PostgreSQL operations: read configs, update timestamps |
| `models/job_config.py` | Typed dataclass; validates `config_context` fields on construction |
| `utils/logger.py` | Configure root logger (format, level, handlers) |

---

## 3. Startup Sequence

```
main.py
  │
  ├─ 1. load_dotenv()
  ├─ 2. configure_logging()
  ├─ 3. Instantiate AIMSMetaDB
  │
  └─ 4. Call loader.register_jobs(scheduler, db)
          │
          ├─ db.get_all_enabled_jobs()  → list of raw DB rows
          │
          ├─ For each row:
          │     ├─ JobConfig.from_db_row(row)   [parse + validate]
          │     │     └─ [INVALID] → log warning, skip
          │     └─ scheduler.add_job(
          │             func   = qrg_job.execute,
          │             trigger= CronTrigger.from_crontab(job.cron_expression),
          │             args   = [job.id],
          │             id     = job.job_name
          │           )
          │
          └─ Log: "Registered N jobs"
  │
  └─ 5. scheduler.start()   [blocking — process stays alive]
```

---

## 4. Job Execution Sequence

```
qrg_job.execute(job_id)
  │
  ├─ 1. db.get_job_by_id(job_id)       → latest raw config
  ├─ 2. JobConfig.from_db_row(row)      → typed config object
  │
  ├─ 3. pairs = [(g, s)
  │              for g in config.assignment_groups
  │              for s in config.statuses]
  │
  ├─ 4. all_records = []
  │     failed_pairs = []
  │
  │     for (group, status) in pairs:
  │       try:
  │         records = qc_api_client.call(group, status)
  │         all_records.extend(records)
  │         log SUCCESS (group, status, len(records))
  │       except Exception as e:
  │         log FAILURE (group, status, str(e))
  │         failed_pairs.append((group, status))
  │
  ├─ 5. if all_records:
  │         csv_bytes = csv_builder.build(all_records)
  │     else:
  │         csv_bytes = None
  │
  ├─ 6. Build email subject, body, attachment filename
  │
  ├─ 7. if csv_bytes:
  │         email_sender.send_with_attachment(
  │             receivers  = config.recipients,
  │             subject    = subject,
  │             body       = body,
  │             attachment = csv_bytes,
  │             filename   = attachment_filename
  │           )
  │     else:
  │         email_sender.send(
  │             receivers = config.recipients,
  │             subject   = subject + " [NO DATA]",
  │             body      = failure_body
  │           )
  │
  ├─ 8. db.update_run_timestamps(
  │         job_id      = job_id,
  │         last_run_at = now,
  │         next_run_at = scheduler.get_job(config.job_name).next_run_time
  │       )
  │
  └─ 9. log completion summary
```

---

## 5. Key Design Decisions

| Decision | Rationale |
|----------|-----------|
| Re-read config from DB at fire time | Ensures any DB updates (new groups, changed statuses) are reflected on the next run without restarting the service |
| In-memory CSV via `io.StringIO` | No disk I/O, no temp-file cleanup, no file-permission issues |
| APScheduler `BlockingScheduler` | Keeps all scheduling inside the Python process; removes OS-level cron dependency |
| One email per run | Avoids flooding recipients when many pairs are configured; provides a single, coherent report |
| Cartesian product fan-out | Directly mirrors the API contract: one `assignment_group` + one `state` per call |
| `JobConfig` dataclass with validation | Catches malformed `config_context` at registration time, not at fire time |
| Skip-and-continue on API failure | Maximises report completeness; partial data is more useful than no data |

---

## 6. Inter-Module Dependency Map

```
main.py
  └─► loader.py       (uses: AIMSMetaDB, JobConfig, APScheduler)
  └─► qrg_job.py      (uses: AIMSMetaDB, qc_api_client, csv_builder, email_sender, JobConfig)

qrg_job.py
  └─► qc_api_client.py
  └─► csv_builder.py
  └─► email_sender.py
  └─► aims_meta_db.py

loader.py
  └─► aims_meta_db.py
  └─► job_config.py

qc_api_client.py   (no internal dependencies)
csv_builder.py     (no internal dependencies)
email_sender.py    (no internal dependencies)
aims_meta_db.py    (no internal dependencies)
job_config.py      (no internal dependencies)
```

---

## 7. Reuse of Existing Code

| Existing Component | Reuse Strategy |
|--------------------|----------------|
| `AIMSMetaDB` class | Extended with 3 new methods: `get_all_enabled_jobs`, `get_job_by_id`, `update_run_timestamps` |
| `send_email` function | Extended with a companion `send_email_with_attachment` function in the same module |
| `DB_CONFIG` from env vars | Unchanged |
| `dotenv` loading pattern | Unchanged |
| `logging` setup | Centralised in `utils/logger.py`; existing pattern preserved |
