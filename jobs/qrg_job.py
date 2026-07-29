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
    api_success_total = 0
    api_ticket_total  = 0

    for group in groups:
        try:
            records, sc, tot = api_client.call(group)
            all_records.extend(records)
            api_success_total += sc
            api_ticket_total  += tot
            logger.info(
                "event=API_SUCCESS job_name=%s group=%s records=%d success=%d total=%d",
                config.job_name, group, len(records), sc, tot,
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
    body_plain, body_html = _build_body(
        config.job_name, run_time, all_records, groups, failed_groups,
        api_success_total, api_ticket_total,
    )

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
    api_success_total: int,
    api_ticket_total: int,
) -> tuple[str, str]:
    run_ts = run_time.strftime("%Y-%m-%d %H:%M:%S")
    successful_groups = len(groups) - len(failed_groups)

    # Ticket counts from API response totals
    total_tickets  = api_ticket_total
    passed_tickets = api_success_total
    failed_tickets = total_tickets - passed_tickets
    pass_rate      = f"{passed_tickets / total_tickets:.0%}" if total_tickets else "N/A"

    # Check-level counts and quality stats per assignment group
    group_stats: dict[str, dict] = defaultdict(lambda: {"PASS": 0, "FAIL": 0, "quality": []})
    for r in all_records:
        grp = r.get("assignment_group", "Unknown")
        cs = r.get("check_status", "")
        if cs in ("PASS", "FAIL"):
            group_stats[grp][cs] += 1

    # Per-ticket grading (deduplicated — grading fields repeat on every check row)
    ticket_grades: dict[str, dict] = {}
    for r in all_records:
        tn = r.get("ticket_number", "")
        if tn and tn not in ticket_grades:
            ticket_grades[tn] = {
                "grade":       r.get("grade"),
                "quality_pct": r.get("quality_pct"),
                "group":       r.get("assignment_group", "Unknown"),
            }

    grade_counts: dict[str, int] = defaultdict(int)
    group_quality: dict[str, list] = defaultdict(list)
    quality_all: list[float] = []
    for td in ticket_grades.values():
        if td["grade"]:
            grade_counts[td["grade"]] += 1
        if td["quality_pct"] is not None:
            quality_all.append(td["quality_pct"])
            group_quality[td["group"]].append(td["quality_pct"])

    avg_quality = sum(quality_all) / len(quality_all) if quality_all else None
    group_avg_quality = {
        g: sum(vals) / len(vals) for g, vals in group_quality.items()
    }

    grading_stats = {
        "grade_counts":      dict(grade_counts),
        "avg_quality":       avg_quality,
        "group_avg_quality": group_avg_quality,
    }

    args = (
        job_name, run_ts, successful_groups, groups, failed_groups,
        total_tickets, passed_tickets, failed_tickets, pass_rate,
        group_stats, all_records, grading_stats,
    )
    return _build_plain(*args), _build_html(*args)


_GRADE_LABELS = {"A": "Excellent", "B": "Good", "C": "Average", "D": "Needs Improvement", "F": "Poor"}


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
    grading_stats: dict,
) -> str:
    groups_note = f"  ({len(failed_groups)} failed)" if failed_groups else ""
    avg_q = grading_stats["avg_quality"]
    avg_q_str = f"{avg_q:.1f}%" if avg_q is not None else "N/A"

    lines = [
        f"QRG Quality Check Report — {job_name}",
        f"Run Time    : {run_ts} UTC",
        f"Groups      : {successful_groups} / {len(groups)} fetched{groups_note}",
        f"Tickets     : {total_tickets} reviewed — {passed_tickets} passed, "
        f"{failed_tickets} failed ({pass_rate} pass rate)",
        f"Avg Quality : {avg_q_str}",
    ]

    grade_counts = grading_stats["grade_counts"]
    if grade_counts:
        badges = "  ".join(
            f"{g}:{grade_counts[g]}" for g in ("A", "B", "C", "D", "F") if grade_counts.get(g)
        )
        lines.append(f"Grades      : {badges}")

    if all_records:
        col = 40
        group_avg_quality = grading_stats["group_avg_quality"]
        lines.append(
            f"\n{'Assignment Group':<{col}} {'PASS':>6} {'FAIL':>6} {'Total':>7} {'Avg Quality':>12}"
        )
        lines.append(f"{'-' * col} {'------':>6} {'------':>6} {'-------':>7} {'------------':>12}")
        for grp in sorted(group_stats):
            p = group_stats[grp]["PASS"]
            f = group_stats[grp]["FAIL"]
            aq = group_avg_quality.get(grp)
            aq_str = f"{aq:.1f}%" if aq is not None else "N/A"
            lines.append(f"{grp:<{col}} {p:>6} {f:>6} {p + f:>7} {aq_str:>12}")
        grand_p = sum(v["PASS"] for v in group_stats.values())
        grand_f = sum(v["FAIL"] for v in group_stats.values())
        lines.append(
            f"{'GRAND TOTAL':<{col}} {grand_p:>6} {grand_f:>6} {grand_p + grand_f:>7} {avg_q_str:>12}"
        )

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


_GRADE_STYLES = {
    "A": ("background:#C6EFCE;", "color:#375623;"),
    "B": ("background:#C6EFCE;", "color:#375623;"),
    "C": ("background:#FFEB9C;", "color:#7D6608;"),
    "D": ("background:#FFC7CE;", "color:#9C0006;"),
    "F": ("background:#FFC7CE;", "color:#9C0006;"),
}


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
    grading_stats: dict,
) -> str:
    groups_note = (
        f'<span style="color:#C00000;font-size:12px;"> ({len(failed_groups)} failed)</span>'
        if failed_groups else ""
    )
    fail_tile_bg = "background:#FFC7CE;" if failed_tickets > 0 else ""
    fail_lbl_clr = "#9C0006" if failed_tickets > 0 else "#666"
    fail_num_clr = "#9C0006" if failed_tickets > 0 else "#333"

    avg_q = grading_stats["avg_quality"]
    avg_q_str = f"{avg_q:.1f}%" if avg_q is not None else "N/A"
    avg_q_clr = "#2F5496" if avg_q is None else (
        "#375623" if avg_q >= 70 else "#9C0006" if avg_q < 50 else "#7D6608"
    )

    # Grade distribution pills
    grade_counts = grading_stats["grade_counts"]
    grade_pills = ""
    for g in ("A", "B", "C", "D", "F"):
        count = grade_counts.get(g, 0)
        bg, fg = _GRADE_STYLES.get(g, ("background:#eee;", "color:#333;"))
        opacity = "1" if count > 0 else "0.35"
        label = _GRADE_LABELS.get(g, g)
        grade_pills += (
            f'<span title="{label}" style="{bg}{fg}opacity:{opacity};'
            f'display:inline-block;padding:4px 10px;border-radius:4px;'
            f'font-weight:bold;font-size:13px;margin-right:6px;">'
            f'{g}&nbsp;&nbsp;{count}</span>'
        )

    quality_section = ""
    if all_records:
        quality_section = f"""
<table cellspacing="8" cellpadding="0" style="width:100%;margin-top:8px;margin-bottom:4px;">
  <tr>
    <td style="padding:16px;border:1px solid #ddd;text-align:center;width:28%;vertical-align:middle;">
      <div style="font-size:11px;color:#666;text-transform:uppercase;letter-spacing:0.5px;">Avg Quality Score</div>
      <div style="font-size:28px;font-weight:bold;color:{avg_q_clr};margin-top:4px;">{avg_q_str}</div>
    </td>
    <td style="padding:16px;border:1px solid #ddd;vertical-align:middle;">
      <div style="font-size:11px;color:#666;text-transform:uppercase;letter-spacing:0.5px;margin-bottom:10px;">Grade Distribution</div>
      <div>{grade_pills}</div>
    </td>
  </tr>
</table>"""

    # Per-group table rows
    group_avg_quality = grading_stats["group_avg_quality"]
    group_rows = ""
    for grp in sorted(group_stats):
        p = group_stats[grp]["PASS"]
        f = group_stats[grp]["FAIL"]
        fail_bg = "background:#FFC7CE;" if f > 0 else ""
        aq = group_avg_quality.get(grp)
        aq_str = f"{aq:.1f}%" if aq is not None else "—"
        aq_clr = (
            "color:#375623;" if aq is not None and aq >= 70
            else "color:#9C0006;" if aq is not None and aq < 50
            else "color:#7D6608;"
        )
        group_rows += (
            f'<tr>'
            f'<td style="padding:6px 10px;border:1px solid #ddd;">{grp}</td>'
            f'<td style="padding:6px 10px;border:1px solid #ddd;text-align:center;background:#C6EFCE;">{p}</td>'
            f'<td style="padding:6px 10px;border:1px solid #ddd;text-align:center;{fail_bg}">{f}</td>'
            f'<td style="padding:6px 10px;border:1px solid #ddd;text-align:center;">{p + f}</td>'
            f'<td style="padding:6px 10px;border:1px solid #ddd;text-align:center;font-weight:bold;{aq_clr}">{aq_str}</td>'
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
        f'<td style="padding:6px 10px;border:1px solid #2F5496;text-align:center;">{avg_q_str}</td>'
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
            '<th style="padding:8px 10px;text-align:center;border:1px solid #2F5496;">Avg Quality</th>'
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

<table cellspacing="8" cellpadding="0" style="width:100%;margin-bottom:4px;">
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

{quality_section}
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
