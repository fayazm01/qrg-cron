import logging
from collections import defaultdict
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

    groups = list(config.assignment_groups)
    api_client = QCApiClient()
    all_records: list[dict] = []
    failed_groups: list[tuple[str, str]] = []

    for group in groups:
        try:
            records = api_client.call(group)
            all_records.extend(records)
            logger.info(
                "event=API_SUCCESS job_name=%s group=%s records=%d",
                config.job_name, group, len(records),
            )
        except Exception as e:
            logger.error(
                "event=API_FAILURE job_name=%s group=%s error=%s",
                config.job_name, group, e,
            )
            failed_groups.append((group, str(e)))

    allowed_states = set(config.statuses)
    before = len(all_records)
    all_records = [r for r in all_records if r.get("state") in allowed_states]
    logger.info(
        "event=STATE_FILTER job_name=%s allowed=%s before=%d after=%d",
        config.job_name, sorted(allowed_states), before, len(all_records),
    )

    report_bytes = report_builder.build(all_records)
    run_ts_display = run_time.strftime("%Y-%m-%d %H:%M")
    subject = f"QRG Quality Report — {config.job_name} — {run_ts_display} UTC"
    if not report_bytes:
        subject += " [NO DATA]"
    elif failed_groups:
        subject += " [PARTIAL]"

    filename = f"{config.job_name}_{run_time.strftime('%Y-%m-%d_%H%M')}.xlsx"
    body_plain, body_html = _build_body(config.job_name, run_time, all_records, groups, failed_groups)

    try:
        if report_bytes:
            email_sender.send_email_with_attachment(
                receivers=config.recipients,
                subject=subject,
                body=body_plain,
                html_body=body_html,
                attachment_bytes=report_bytes,
                attachment_filename=filename,
            )
        else:
            email_sender.send_email(
                receivers=config.recipients,
                subject=subject,
                body=body_plain,
                html_body=body_html,
            )
    except Exception as e:
        logger.error("event=EMAIL_FAILED job_name=%s error=%s", config.job_name, e)

    completed_at = datetime.now(timezone.utc)
    _update_timestamps(db, config, run_time)
    _log_job_run(db, config, run_time, completed_at, all_records, groups, failed_groups)

    logger.info(
        "event=JOB_COMPLETE job_id=%d job_name=%s total_records=%d failed_groups=%d",
        config.id, config.job_name, len(all_records), len(failed_groups),
    )


def _build_body(
    job_name: str,
    run_time: datetime,
    all_records: list[dict],
    groups: list[str],
    failed_groups: list[tuple[str, str]],
) -> tuple[str, str]:
    run_ts = run_time.strftime("%Y-%m-%d %H:%M:%S")
    successful_groups = len(groups) - len(failed_groups)

    # Ticket-level pass/fail: a ticket fails if any check row is FAIL
    ticket_status: dict[str, str] = {}
    for r in all_records:
        tn = r.get("ticket_number", "")
        if not tn:
            continue
        if tn not in ticket_status:
            ticket_status[tn] = "PASS"
        if r.get("check_status") == "FAIL":
            ticket_status[tn] = "FAIL"

    total_tickets  = len(ticket_status)
    failed_tickets = sum(1 for s in ticket_status.values() if s == "FAIL")
    passed_tickets = total_tickets - failed_tickets
    pass_rate      = f"{passed_tickets / total_tickets:.0%}" if total_tickets else "N/A"

    # Check-level counts per assignment group
    group_stats: dict[str, dict] = defaultdict(lambda: {"PASS": 0, "FAIL": 0})
    for r in all_records:
        grp = r.get("assignment_group", "Unknown")
        cs = r.get("check_status", "")
        if cs in ("PASS", "FAIL"):
            group_stats[grp][cs] += 1

    args = (
        job_name, run_ts, successful_groups, groups, failed_groups,
        total_tickets, passed_tickets, failed_tickets, pass_rate,
        group_stats, all_records,
    )
    return _build_plain(*args), _build_html(*args)


def _build_plain(
    job_name: str,
    run_ts: str,
    successful_groups: int,
    groups: list[str],
    failed_groups: list[tuple[str, str]],
    total_tickets: int,
    passed_tickets: int,
    failed_tickets: int,
    pass_rate: str,
    group_stats: dict,
    all_records: list[dict],
) -> str:
    groups_note = f"  ({len(failed_groups)} failed)" if failed_groups else ""
    lines = [
        f"QRG Quality Check Report — {job_name}",
        f"Run Time : {run_ts} UTC",
        f"Groups   : {successful_groups} / {len(groups)} fetched{groups_note}",
        f"Tickets  : {total_tickets} reviewed — {passed_tickets} passed, "
        f"{failed_tickets} failed ({pass_rate} pass rate)",
    ]

    if all_records:
        col = 40
        lines.append(f"\n{'Assignment Group':<{col}} {'PASS':>6} {'FAIL':>6} {'Total':>7}")
        lines.append(f"{'-' * col} {'------':>6} {'------':>6} {'-------':>7}")
        for grp in sorted(group_stats):
            p = group_stats[grp]["PASS"]
            f = group_stats[grp]["FAIL"]
            lines.append(f"{grp:<{col}} {p:>6} {f:>6} {p + f:>7}")
        grand_p = sum(v["PASS"] for v in group_stats.values())
        grand_f = sum(v["FAIL"] for v in group_stats.values())
        lines.append(f"{'GRAND TOTAL':<{col}} {grand_p:>6} {grand_f:>6} {grand_p + grand_f:>7}")

    if failed_groups:
        lines.append("\nGroups not fetched (API error):")
        for group, error in failed_groups:
            lines.append(f"  - {group}: {error}")

    if all_records:
        lines.append(
            "\nSee the attached Excel file for full ticket-level details "
            "(Pivot, Summary, and Details sheets)."
        )
    else:
        lines.extend([
            "\nAll API calls failed — no report was generated.",
            "Please check QC API availability and review the application logs.",
        ])

    return "\n".join(lines)


def _build_html(
    job_name: str,
    run_ts: str,
    successful_groups: int,
    groups: list[str],
    failed_groups: list[tuple[str, str]],
    total_tickets: int,
    passed_tickets: int,
    failed_tickets: int,
    pass_rate: str,
    group_stats: dict,
    all_records: list[dict],
) -> str:
    groups_note = (
        f'<span style="color:#C00000;font-size:12px;"> ({len(failed_groups)} failed)</span>'
        if failed_groups else ""
    )
    fail_tile_bg = "background:#FFC7CE;" if failed_tickets > 0 else ""
    fail_lbl_clr = "#9C0006" if failed_tickets > 0 else "#666"
    fail_num_clr = "#9C0006" if failed_tickets > 0 else "#333"

    # Per-group table rows
    group_rows = ""
    for grp in sorted(group_stats):
        p = group_stats[grp]["PASS"]
        f = group_stats[grp]["FAIL"]
        fail_bg = "background:#FFC7CE;" if f > 0 else ""
        group_rows += (
            f'<tr>'
            f'<td style="padding:6px 10px;border:1px solid #ddd;">{grp}</td>'
            f'<td style="padding:6px 10px;border:1px solid #ddd;text-align:center;background:#C6EFCE;">{p}</td>'
            f'<td style="padding:6px 10px;border:1px solid #ddd;text-align:center;{fail_bg}">{f}</td>'
            f'<td style="padding:6px 10px;border:1px solid #ddd;text-align:center;">{p + f}</td>'
            f'</tr>'
        )
    grand_p = sum(v["PASS"] for v in group_stats.values())
    grand_f = sum(v["FAIL"] for v in group_stats.values())
    group_rows += (
        f'<tr style="background:#2F5496;color:white;font-weight:bold;">'
        f'<td style="padding:6px 10px;border:1px solid #2F5496;">Grand Total</td>'
        f'<td style="padding:6px 10px;border:1px solid #2F5496;text-align:center;">{grand_p}</td>'
        f'<td style="padding:6px 10px;border:1px solid #2F5496;text-align:center;">{grand_f}</td>'
        f'<td style="padding:6px 10px;border:1px solid #2F5496;text-align:center;">{grand_p + grand_f}</td>'
        f'</tr>'
    )

    group_section = ""
    if all_records:
        group_section = (
            '<h3 style="color:#2F5496;margin:24px 0 8px 0;">Check Results by Assignment Group</h3>'
            '<table style="width:100%;border-collapse:collapse;font-size:14px;">'
            '<thead><tr style="background:#2F5496;color:white;">'
            '<th style="padding:8px 10px;text-align:left;border:1px solid #2F5496;">Assignment Group</th>'
            '<th style="padding:8px 10px;text-align:center;border:1px solid #2F5496;">PASS</th>'
            '<th style="padding:8px 10px;text-align:center;border:1px solid #2F5496;">FAIL</th>'
            '<th style="padding:8px 10px;text-align:center;border:1px solid #2F5496;">Total Checks</th>'
            '</tr></thead>'
            f'<tbody>{group_rows}</tbody>'
            '</table>'
        )

    failed_section = ""
    if failed_groups:
        items = "".join(
            f'<li style="margin:4px 0;"><code>{g}</code> &mdash; {e}</li>'
            for g, e in failed_groups
        )
        failed_section = (
            '<div style="margin:20px 0;padding:12px 16px;background:#FFF3CD;border-left:4px solid #FFA500;">'
            '<strong style="color:#856404;">Groups not fetched (API error):</strong>'
            f'<ul style="margin:8px 0 0 0;padding-left:20px;">{items}</ul>'
            '</div>'
        )

    if all_records:
        footer = (
            '<p style="color:#555;font-style:italic;margin-top:24px;">'
            'See the attached Excel file for full ticket-level details '
            '(Pivot, Summary, and Details sheets).'
            '</p>'
        )
    else:
        footer = (
            '<div style="margin:20px 0;padding:12px 16px;background:#FFC7CE;border-left:4px solid #C00000;">'
            '<strong>All API calls failed &mdash; no report was generated.</strong><br>'
            'Please check QC API availability and review the application logs.'
            '</div>'
        )

    return f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8"></head>
<body style="font-family:Arial,sans-serif;color:#333;max-width:720px;margin:0 auto;padding:20px;font-size:14px;">

<h2 style="color:#2F5496;border-bottom:2px solid #2F5496;padding-bottom:8px;margin-top:0;">
  QRG Quality Check Report
</h2>

<table cellspacing="0" cellpadding="2" style="font-size:14px;margin-bottom:20px;">
  <tr>
    <td style="color:#666;padding-right:16px;">Job</td>
    <td><strong>{job_name}</strong></td>
  </tr>
  <tr>
    <td style="color:#666;padding-right:16px;">Run Time</td>
    <td>{run_ts} UTC</td>
  </tr>
  <tr>
    <td style="color:#666;padding-right:16px;">Groups Fetched</td>
    <td>{successful_groups} / {len(groups)}{groups_note}</td>
  </tr>
</table>

<table cellspacing="8" cellpadding="0" style="width:100%;margin-bottom:8px;">
  <tr>
    <td style="padding:16px;border:1px solid #ddd;text-align:center;width:24%;">
      <div style="font-size:11px;color:#666;text-transform:uppercase;letter-spacing:0.5px;">Tickets Reviewed</div>
      <div style="font-size:28px;font-weight:bold;color:#333;margin-top:4px;">{total_tickets}</div>
    </td>
    <td style="padding:16px;border:1px solid #ddd;text-align:center;width:24%;background:#C6EFCE;">
      <div style="font-size:11px;color:#375623;text-transform:uppercase;letter-spacing:0.5px;">Passed</div>
      <div style="font-size:28px;font-weight:bold;color:#375623;margin-top:4px;">{passed_tickets}</div>
    </td>
    <td style="padding:16px;border:1px solid #ddd;text-align:center;width:24%;{fail_tile_bg}">
      <div style="font-size:11px;color:{fail_lbl_clr};text-transform:uppercase;letter-spacing:0.5px;">Failed</div>
      <div style="font-size:28px;font-weight:bold;color:{fail_num_clr};margin-top:4px;">{failed_tickets}</div>
    </td>
    <td style="padding:16px;border:1px solid #ddd;text-align:center;width:24%;">
      <div style="font-size:11px;color:#666;text-transform:uppercase;letter-spacing:0.5px;">Pass Rate</div>
      <div style="font-size:28px;font-weight:bold;color:#2F5496;margin-top:4px;">{pass_rate}</div>
    </td>
  </tr>
</table>

{group_section}
{failed_section}
{footer}

<hr style="border:none;border-top:1px solid #eee;margin-top:32px;">
<p style="font-size:11px;color:#aaa;margin:8px 0 0 0;">Automated message from the QRG Cron service.</p>
</body>
</html>"""


def _log_job_run(
    db: AIMSMetaDB,
    config: JobConfig,
    started_at: datetime,
    completed_at: datetime,
    all_records: list[dict],
    groups: list[str],
    failed_groups: list[tuple[str, str]],
) -> None:
    total = len(groups)
    failed = len(failed_groups)
    successful = total - failed

    if successful == 0:
        status = "FAILED"
    else:
        status = "COMPLETED"

    payload = {
        "total_groups":      total,
        "successful_groups": successful,
        "failed_groups":     [{"group": g} for g, _ in failed_groups],
        "total_records":     len(all_records),
    }

    error_message = (
        "; ".join(f"{g}: {e}" for g, e in failed_groups)
        if failed_groups else None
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
