import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone

from croniter import croniter

from builders import report_builder
from clients.qc_api_client import QCApiClient
from constants import FAIL, GRADE_COLOUR, GRADE_LABELS, GREEN_PASS, PASS, RED_FAIL, YELLOW_WARN
from db.aims_meta_db import AIMSMetaDB
from models.job_config import JobConfig
from notifications import email_sender

logger = logging.getLogger(__name__)

# ── Constants ──────────────────────────────────────────────────────────────────

_FMT_DISPLAY           = "%Y-%m-%d %H:%M"
_FMT_LOG               = "%Y-%m-%d %H:%M:%S"
_FMT_FILE              = "%Y-%m-%d_%H%M"
_PLAIN_GROUP_COL_WIDTH = 40

_GRADE_TEXT_COLOUR = {GREEN_PASS: "#375623", YELLOW_WARN: "#7D6608", RED_FAIL: "#9C0006"}
_GRADE_STYLES = {
    g: (f"background:#{c};", f"color:{_GRADE_TEXT_COLOUR[c]};")
    for g, c in GRADE_COLOUR.items()
}


# ── RunStats dataclass ─────────────────────────────────────────────────────────

@dataclass
class RunStats:
    job_name:        str
    run_ts:          str
    pairs:           list
    failed_pairs:    list
    successful_pairs: int
    total_tickets:   int
    passed_tickets:  int
    failed_tickets:  int
    pass_rate:       str
    group_stats:     dict
    grand_pass:      int
    grand_fail:      int
    all_records:     list
    grading_stats:   dict


# ── Public entry point ─────────────────────────────────────────────────────────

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

    if not config.enabled:
        logger.warning("event=JOB_SKIPPED job_id=%d job_name=%s reason=disabled", config.id, config.job_name)
        return

    logger.info("event=JOB_START job_id=%d job_name=%s", config.id, config.job_name)

    pairs = [(g, s) for g in config.assignment_groups for s in config.statuses]
    api_client = QCApiClient()
    all_records: list[dict] = []
    failed_pairs: list[tuple[str, str, str]] = []
    api_success_total = 0
    api_ticket_total  = 0

    for group, state in pairs:
        try:
            records, sc, tot = api_client.call(group, state)
            all_records.extend(records)
            api_success_total += sc
            api_ticket_total  += tot
            logger.info(
                "event=API_SUCCESS job_name=%s group=%s state=%s records=%d success=%d total=%d",
                config.job_name, group, state, len(records), sc, tot,
            )
        except Exception as e:
            logger.error(
                "event=API_FAILURE job_name=%s group=%s state=%s error=%s",
                config.job_name, group, state, e,
            )
            failed_pairs.append((group, state, str(e)))

    report_bytes    = report_builder.build(all_records)
    run_ts_display  = run_time.strftime(_FMT_DISPLAY)
    subject         = f"QRG Quality Report — {config.job_name} — {run_ts_display} UTC"
    if not report_bytes:
        subject += " [NO DATA]"
    elif failed_pairs:
        subject += " [PARTIAL]"

    filename = f"{config.job_name}_{run_time.strftime(_FMT_FILE)}.xlsx"
    body_plain, body_html = _build_body(
        config.job_name, run_time, all_records, pairs, failed_pairs,
        api_success_total, api_ticket_total,
    )

    email_ok = True
    try:
        email_sender.send_email(
            receivers=config.recipients,
            subject=subject,
            body=body_plain,
            html_body=body_html,
            attachment_bytes=report_bytes,
            attachment_filename=filename if report_bytes else None,
        )
    except Exception as e:
        logger.error("event=EMAIL_FAILED job_name=%s error=%s", config.job_name, e)
        email_ok = False

    completed_at = datetime.now(timezone.utc)
    _update_timestamps(db, config, run_time)
    _log_job_run(db, config, run_time, completed_at, all_records, pairs, failed_pairs, email_ok)

    logger.info(
        "event=JOB_COMPLETE job_id=%d job_name=%s total_records=%d failed_pairs=%d",
        config.id, config.job_name, len(all_records), len(failed_pairs),
    )


# ── Stats computation ──────────────────────────────────────────────────────────

def _compute_run_stats(
    job_name: str,
    run_time: datetime,
    all_records: list[dict],
    pairs: list[tuple[str, str]],
    failed_pairs: list[tuple[str, str, str]],
    api_success_total: int,
    api_ticket_total: int,
) -> RunStats:
    run_ts            = run_time.strftime(_FMT_LOG)
    successful_pairs  = len(pairs) - len(failed_pairs)
    total_tickets     = api_ticket_total
    passed_tickets    = api_success_total
    failed_tickets    = total_tickets - passed_tickets
    pass_rate         = f"{passed_tickets / total_tickets:.0%}" if total_tickets else "N/A"

    group_stats: dict[str, dict] = defaultdict(lambda: {PASS: 0, FAIL: 0, "quality": []})
    for r in all_records:
        grp = r.get("assignment_group", "Unknown")
        cs  = r.get("check_status", "")
        if cs in (PASS, FAIL):
            group_stats[grp][cs] += 1

    ticket_grades: dict[str, dict] = {}
    for r in all_records:
        tn = r.get("ticket_number", "")
        if tn and tn not in ticket_grades:
            ticket_grades[tn] = {
                "grade":       r.get("grade"),
                "quality_pct": r.get("quality_pct"),
                "group":       r.get("assignment_group", "Unknown"),
            }

    grade_counts:  dict[str, int]  = defaultdict(int)
    group_quality: dict[str, list] = defaultdict(list)
    quality_all:   list[float]     = []
    for td in ticket_grades.values():
        if td["grade"]:
            grade_counts[td["grade"]] += 1
        if td["quality_pct"] is not None:
            quality_all.append(td["quality_pct"])
            group_quality[td["group"]].append(td["quality_pct"])

    avg_quality       = sum(quality_all) / len(quality_all) if quality_all else None
    group_avg_quality = {g: sum(v) / len(v) for g, v in group_quality.items()}

    grand_pass = sum(s[PASS] for s in group_stats.values())
    grand_fail = sum(s[FAIL] for s in group_stats.values())

    return RunStats(
        job_name=job_name,
        run_ts=run_ts,
        pairs=pairs,
        failed_pairs=failed_pairs,
        successful_pairs=successful_pairs,
        total_tickets=total_tickets,
        passed_tickets=passed_tickets,
        failed_tickets=failed_tickets,
        pass_rate=pass_rate,
        group_stats=dict(group_stats),
        grand_pass=grand_pass,
        grand_fail=grand_fail,
        all_records=all_records,
        grading_stats={
            "grade_counts":      dict(grade_counts),
            "avg_quality":       avg_quality,
            "group_avg_quality": group_avg_quality,
        },
    )


def _build_body(
    job_name: str,
    run_time: datetime,
    all_records: list[dict],
    pairs: list[tuple[str, str]],
    failed_pairs: list[tuple[str, str, str]],
    api_success_total: int,
    api_ticket_total: int,
) -> tuple[str, str]:
    stats = _compute_run_stats(
        job_name, run_time, all_records, pairs, failed_pairs,
        api_success_total, api_ticket_total,
    )
    return _build_plain(stats), _build_html(stats)


# ── Plain-text renderer ────────────────────────────────────────────────────────

def _build_plain(stats: RunStats) -> str:
    pairs_note = f"  ({len(stats.failed_pairs)} failed)" if stats.failed_pairs else ""
    avg_q      = stats.grading_stats["avg_quality"]
    avg_q_str  = f"{avg_q:.1f}%" if avg_q is not None else "N/A"

    lines = [
        f"QRG Quality Check Report — {stats.job_name}",
        f"Run Time    : {stats.run_ts} UTC",
        f"Pairs       : {stats.successful_pairs} / {len(stats.pairs)} fetched{pairs_note}",
        f"Tickets     : {stats.total_tickets} reviewed — {stats.passed_tickets} passed, "
        f"{stats.failed_tickets} failed ({stats.pass_rate} pass rate)",
        f"Avg Quality : {avg_q_str}",
    ]

    grade_counts = stats.grading_stats["grade_counts"]
    if grade_counts:
        badges = "  ".join(
            f"{g}:{grade_counts[g]}" for g in GRADE_COLOUR if grade_counts.get(g)
        )
        lines.append(f"Grades      : {badges}")

    if stats.all_records:
        col               = _PLAIN_GROUP_COL_WIDTH
        group_avg_quality = stats.grading_stats["group_avg_quality"]
        lines.append(
            f"\n{'Assignment Group':<{col}} {'PASS':>6} {'FAIL':>6} {'Total':>7} {'Avg Quality':>12}"
        )
        lines.append(f"{'-' * col} {'------':>6} {'------':>6} {'-------':>7} {'------------':>12}")
        for grp in sorted(stats.group_stats):
            p      = stats.group_stats[grp][PASS]
            f_     = stats.group_stats[grp][FAIL]
            aq     = group_avg_quality.get(grp)
            aq_str = f"{aq:.1f}%" if aq is not None else "N/A"
            lines.append(f"{grp:<{col}} {p:>6} {f_:>6} {p + f_:>7} {aq_str:>12}")
        lines.append(
            f"{'GRAND TOTAL':<{col}} {stats.grand_pass:>6} {stats.grand_fail:>6} "
            f"{stats.grand_pass + stats.grand_fail:>7} {avg_q_str:>12}"
        )

    if stats.failed_pairs:
        lines.append("\nPairs not fetched (API error):")
        for group, state, error in stats.failed_pairs:
            lines.append(f"  - ({group}, {state}): {error}")

    if stats.all_records:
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


# ── HTML renderer sub-functions ────────────────────────────────────────────────

def _render_metric_tiles(stats: RunStats) -> str:
    fail_tile_bg = f"background:#{RED_FAIL};" if stats.failed_tickets > 0 else ""
    fail_lbl_clr = "#9C0006" if stats.failed_tickets > 0 else "#666"
    fail_num_clr = "#9C0006" if stats.failed_tickets > 0 else "#333"
    return (
        f'<table cellspacing="8" cellpadding="0" style="width:100%;margin-bottom:4px;"><tr>'
        f'<td style="padding:16px;border:1px solid #ddd;text-align:center;width:24%;">'
        f'<div style="font-size:11px;color:#666;text-transform:uppercase;letter-spacing:0.5px;">Tickets Reviewed</div>'
        f'<div style="font-size:28px;font-weight:bold;color:#333;margin-top:4px;">{stats.total_tickets}</div>'
        f'</td>'
        f'<td style="padding:16px;border:1px solid #ddd;text-align:center;width:24%;background:#{GREEN_PASS};">'
        f'<div style="font-size:11px;color:#375623;text-transform:uppercase;letter-spacing:0.5px;">Passed</div>'
        f'<div style="font-size:28px;font-weight:bold;color:#375623;margin-top:4px;">{stats.passed_tickets}</div>'
        f'</td>'
        f'<td style="padding:16px;border:1px solid #ddd;text-align:center;width:24%;{fail_tile_bg}">'
        f'<div style="font-size:11px;color:{fail_lbl_clr};text-transform:uppercase;letter-spacing:0.5px;">Failed</div>'
        f'<div style="font-size:28px;font-weight:bold;color:{fail_num_clr};margin-top:4px;">{stats.failed_tickets}</div>'
        f'</td>'
        f'<td style="padding:16px;border:1px solid #ddd;text-align:center;width:24%;">'
        f'<div style="font-size:11px;color:#666;text-transform:uppercase;letter-spacing:0.5px;">Pass Rate</div>'
        f'<div style="font-size:28px;font-weight:bold;color:#2F5496;margin-top:4px;">{stats.pass_rate}</div>'
        f'</td>'
        f'</tr></table>'
    )


def _render_grade_pills(stats: RunStats) -> str:
    grade_counts = stats.grading_stats["grade_counts"]
    pills = ""
    for g in GRADE_COLOUR:
        count   = grade_counts.get(g, 0)
        bg, fg  = _GRADE_STYLES.get(g, ("background:#eee;", "color:#333;"))
        opacity = "1" if count > 0 else "0.35"
        label   = GRADE_LABELS.get(g, g)
        pills += (
            f'<span title="{label}" style="{bg}{fg}opacity:{opacity};'
            f'display:inline-block;padding:4px 10px;border-radius:4px;'
            f'font-weight:bold;font-size:13px;margin-right:6px;">'
            f'{g}&nbsp;&nbsp;{count}</span>'
        )
    return pills


def _render_group_table(stats: RunStats) -> str:
    if not stats.all_records:
        return ""
    avg_q     = stats.grading_stats["avg_quality"]
    avg_q_str = f"{avg_q:.1f}%" if avg_q is not None else "N/A"
    group_avg = stats.grading_stats["group_avg_quality"]

    rows = ""
    for grp in sorted(stats.group_stats):
        p       = stats.group_stats[grp][PASS]
        f_      = stats.group_stats[grp][FAIL]
        fail_bg = f"background:#{RED_FAIL};" if f_ > 0 else ""
        aq      = group_avg.get(grp)
        aq_str  = f"{aq:.1f}%" if aq is not None else "—"
        aq_clr  = (
            "color:#375623;" if aq is not None and aq >= 70
            else "color:#9C0006;" if aq is not None and aq < 50
            else "color:#7D6608;"
        )
        rows += (
            f'<tr>'
            f'<td style="padding:6px 10px;border:1px solid #ddd;">{grp}</td>'
            f'<td style="padding:6px 10px;border:1px solid #ddd;text-align:center;background:#{GREEN_PASS};">{p}</td>'
            f'<td style="padding:6px 10px;border:1px solid #ddd;text-align:center;{fail_bg}">{f_}</td>'
            f'<td style="padding:6px 10px;border:1px solid #ddd;text-align:center;">{p + f_}</td>'
            f'<td style="padding:6px 10px;border:1px solid #ddd;text-align:center;font-weight:bold;{aq_clr}">{aq_str}</td>'
            f'</tr>'
        )
    rows += (
        f'<tr style="background:#2F5496;color:white;font-weight:bold;">'
        f'<td style="padding:6px 10px;border:1px solid #2F5496;">Grand Total</td>'
        f'<td style="padding:6px 10px;border:1px solid #2F5496;text-align:center;">{stats.grand_pass}</td>'
        f'<td style="padding:6px 10px;border:1px solid #2F5496;text-align:center;">{stats.grand_fail}</td>'
        f'<td style="padding:6px 10px;border:1px solid #2F5496;text-align:center;">{stats.grand_pass + stats.grand_fail}</td>'
        f'<td style="padding:6px 10px;border:1px solid #2F5496;text-align:center;">{avg_q_str}</td>'
        f'</tr>'
    )
    return (
        '<h3 style="color:#2F5496;margin:24px 0 8px 0;">Check Results by Assignment Group</h3>'
        '<table style="width:100%;border-collapse:collapse;font-size:14px;">'
        '<thead><tr style="background:#2F5496;color:white;">'
        '<th style="padding:8px 10px;text-align:left;border:1px solid #2F5496;">Assignment Group</th>'
        '<th style="padding:8px 10px;text-align:center;border:1px solid #2F5496;">PASS</th>'
        '<th style="padding:8px 10px;text-align:center;border:1px solid #2F5496;">FAIL</th>'
        '<th style="padding:8px 10px;text-align:center;border:1px solid #2F5496;">Total Checks</th>'
        '<th style="padding:8px 10px;text-align:center;border:1px solid #2F5496;">Avg Quality</th>'
        f'</tr></thead><tbody>{rows}</tbody></table>'
    )


def _build_html(stats: RunStats) -> str:
    pairs_note = (
        f'<span style="color:#C00000;font-size:12px;"> ({len(stats.failed_pairs)} failed)</span>'
        if stats.failed_pairs else ""
    )
    avg_q     = stats.grading_stats["avg_quality"]
    avg_q_str = f"{avg_q:.1f}%" if avg_q is not None else "N/A"
    avg_q_clr = "#2F5496" if avg_q is None else (
        "#375623" if avg_q >= 70 else "#9C0006" if avg_q < 50 else "#7D6608"
    )

    metric_tiles  = _render_metric_tiles(stats)
    grade_pills   = _render_grade_pills(stats)
    group_section = _render_group_table(stats)

    quality_section = ""
    if stats.all_records:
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

    failed_section = ""
    if stats.failed_pairs:
        items = "".join(
            f'<li style="margin:4px 0;"><code>({g}, {s})</code> &mdash; {e}</li>'
            for g, s, e in stats.failed_pairs
        )
        failed_section = (
            '<div style="margin:20px 0;padding:12px 16px;background:#FFF3CD;border-left:4px solid #FFA500;">'
            '<strong style="color:#856404;">Pairs not fetched (API error):</strong>'
            f'<ul style="margin:8px 0 0 0;padding-left:20px;">{items}</ul>'
            '</div>'
        )

    footer = (
        '<p style="color:#555;font-style:italic;margin-top:24px;">'
        'See the attached Excel file for full ticket-level details '
        '(Pivot, Summary, and Details sheets).'
        '</p>'
        if stats.all_records else
        f'<div style="margin:20px 0;padding:12px 16px;background:#{RED_FAIL};border-left:4px solid #C00000;">'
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
  <tr><td style="color:#666;padding-right:16px;">Job</td><td><strong>{stats.job_name}</strong></td></tr>
  <tr><td style="color:#666;padding-right:16px;">Run Time</td><td>{stats.run_ts} UTC</td></tr>
  <tr><td style="color:#666;padding-right:16px;">Pairs Fetched</td><td>{stats.successful_pairs} / {len(stats.pairs)}{pairs_note}</td></tr>
</table>

{metric_tiles}
{quality_section}
{group_section}
{failed_section}
{footer}

<hr style="border:none;border-top:1px solid #eee;margin-top:32px;">
<p style="font-size:11px;color:#aaa;margin:8px 0 0 0;">Automated message from the QRG Cron service.</p>
</body>
</html>"""


# ── DB helpers ─────────────────────────────────────────────────────────────────

def _log_job_run(
    db: AIMSMetaDB,
    config: JobConfig,
    started_at: datetime,
    completed_at: datetime,
    all_records: list[dict],
    pairs: list[tuple[str, str]],
    failed_pairs: list[tuple[str, str, str]],
    email_ok: bool,
) -> None:
    total      = len(pairs)
    failed     = len(failed_pairs)
    successful = total - failed

    if successful == 0:
        status = "FAILED"
    elif not email_ok:
        status = "EMAIL_FAILED"
    else:
        status = "COMPLETED"

    payload = {
        "total_pairs":      total,
        "successful_pairs": successful,
        "failed_pairs":     [{"group": g, "state": s} for g, s, _ in failed_pairs],
        "total_records":    len(all_records),
    }
    error_message = (
        "; ".join(f"({g}, {s}): {e}" for g, s, e in failed_pairs)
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
