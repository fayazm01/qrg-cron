import logging
from datetime import datetime, timezone

from croniter import croniter

from builders import report_builder
from clients.qc_api_client import QCApiClient
from db.aims_meta_db import AIMSMetaDB
from models.job_config import JobConfig
from notifications import email_sender

logger = logging.getLogger(__name__)


def execute(job_id: int) -> None:
    run_time = datetime.now(timezone.utc)
    db = AIMSMetaDB()

    row = db.get_job_by_id(job_id)
    if not row:
        logger.error("event=JOB_ERROR job_id=%d error=not_found_in_db", job_id)
        return

    try:
        config = JobConfig.from_db_row(row)
    except ValueError as e:
        logger.error("event=JOB_ERROR job_id=%d error=invalid_config detail=%s", job_id, e)
        return

    logger.info("event=JOB_START job_id=%d job_name=%s", config.id, config.job_name)

    pairs = [(g, s) for g in config.assignment_groups for s in config.statuses]
    api_client = QCApiClient()
    all_records: list[dict] = []
    failed_pairs: list[tuple[str, str, str]] = []

    for group, status in pairs:
        try:
            records = api_client.call(group, status)
            all_records.extend(records)
            logger.info(
                "event=API_SUCCESS job_name=%s pair=(%s,%s) records=%d",
                config.job_name, group, status, len(records),
            )
        except Exception as e:
            logger.error(
                "event=API_FAILURE job_name=%s pair=(%s,%s) error=%s",
                config.job_name, group, status, e,
            )
            failed_pairs.append((group, status, str(e)))

    report_bytes = report_builder.build(all_records)
    run_ts_display = run_time.strftime("%Y-%m-%d %H:%M")
    subject = f"QRG Quality Report — {config.job_name} — {run_ts_display} UTC"
    filename = f"{config.job_name}_{run_time.strftime('%Y-%m-%d_%H%M')}.xlsx"
    body = _build_body(config.job_name, run_time, all_records, pairs, failed_pairs)

    try:
        if report_bytes:
            email_sender.send_email_with_attachment(
                receivers=config.recipients,
                subject=subject,
                body=body,
                attachment_bytes=report_bytes,
                attachment_filename=filename,
            )
        else:
            email_sender.send_email(
                receivers=config.recipients,
                subject=subject + " [NO DATA]",
                body=body,
            )
    except Exception as e:
        logger.error("event=EMAIL_FAILED job_name=%s error=%s", config.job_name, e)

    completed_at = datetime.now(timezone.utc)
    _update_timestamps(db, config, run_time)
    _log_job_run(db, config, run_time, completed_at, all_records, pairs, failed_pairs)

    logger.info(
        "event=JOB_COMPLETE job_id=%d job_name=%s total_records=%d failed_pairs=%d",
        config.id, config.job_name, len(all_records), len(failed_pairs),
    )


def _build_body(
    job_name: str,
    run_time: datetime,
    all_records: list[dict],
    pairs: list[tuple],
    failed_pairs: list[tuple[str, str, str]],
) -> str:
    run_ts = run_time.strftime("%Y-%m-%d %H:%M:%S")
    successful = len(pairs) - len(failed_pairs)

    lines = [
        "QRG Quality Check Report",
        f"Job:        {job_name}",
        f"Run Time:   {run_ts} UTC",
        f"Records:    {len(all_records)}",
        f"Pairs Run:  {successful} / {len(pairs)}",
    ]

    if failed_pairs:
        lines.append("\nSkipped pairs (failed):")
        for group, status, error in failed_pairs:
            lines.append(f"  - ({group}, {status}) — {error}")

    if all_records:
        lines.append("\nPlease review the attached Excel report for full details.")
    else:
        lines.extend([
            "\nAll API calls failed. No report was generated.",
            "Please check the Quality Check API availability and review the application logs.",
        ])

    return "\n".join(lines)


def _log_job_run(
    db: AIMSMetaDB,
    config: JobConfig,
    started_at: datetime,
    completed_at: datetime,
    all_records: list[dict],
    pairs: list[tuple],
    failed_pairs: list[tuple[str, str, str]],
) -> None:
    total = len(pairs)
    failed = len(failed_pairs)
    successful = total - failed

    if failed == 0:
        status = "success"
    elif successful == 0:
        status = "failed"
    else:
        status = "partial"

    payload = {
        "total_pairs":      total,
        "successful_pairs": successful,
        "failed_pairs":     [{"group": g, "status": s} for g, s, _ in failed_pairs],
        "total_records":    len(all_records),
    }

    error_message = (
        "; ".join(f"({g},{s}): {e}" for g, s, e in failed_pairs)
        if failed_pairs else None
    )

    scheduled_at = croniter(config.cron_expression, started_at).get_prev(datetime)

    db.insert_job_run(
        job_id=config.job_name,
        config_id=config.id,
        status=status,
        scheduled_at=scheduled_at,
        started_at=started_at,
        completed_at=completed_at,
        payload=payload,
        error_message=error_message,
    )


def _update_timestamps(db: AIMSMetaDB, config: JobConfig, run_time: datetime) -> None:
    try:
        next_run = croniter(config.cron_expression, run_time).get_next(datetime)
        db.update_run_timestamps(config.id, run_time, next_run)
    except Exception as e:
        logger.error(
            "event=DB_UPDATE_FAILED job_id=%d job_name=%s error=%s",
            config.id, config.job_name, e,
        )
