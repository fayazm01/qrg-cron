import io
import logging
from collections import defaultdict

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from constants import BLUE_HEADER, FAIL, FAILURE, GRADE_COLOUR, GREEN_PASS, NA, PASS, RED_FAIL, SUCCESS, YELLOW_WARN

logger = logging.getLogger(__name__)

# ── Styles ────────────────────────────────────────────────────────────────────
_HEADER_FONT   = Font(bold=True, color="FFFFFF")
_HEADER_FILL   = PatternFill(start_color=BLUE_HEADER,  end_color=BLUE_HEADER,  fill_type="solid")

_SUBTOTAL_FONT = Font(bold=True)
_SUBTOTAL_FILL = PatternFill(start_color="D9E1F2",     end_color="D9E1F2",     fill_type="solid")

_GRANDTOT_FONT = Font(bold=True, color="FFFFFF")
_GRANDTOT_FILL = PatternFill(start_color=BLUE_HEADER,  end_color=BLUE_HEADER,  fill_type="solid")

_PASS_FILL     = PatternFill(start_color=GREEN_PASS,   end_color=GREEN_PASS,   fill_type="solid")
_FAIL_FILL     = PatternFill(start_color=RED_FAIL,     end_color=RED_FAIL,     fill_type="solid")
_NA_FILL       = PatternFill(start_color="EDEDED",     end_color="EDEDED",     fill_type="solid")
_WARN_FILL     = PatternFill(start_color=YELLOW_WARN,  end_color=YELLOW_WARN,  fill_type="solid")

_FILL_BY_COLOUR = {GREEN_PASS: _PASS_FILL, RED_FAIL: _FAIL_FILL, YELLOW_WARN: _WARN_FILL}
_GRADE_FILLS    = {g: _FILL_BY_COLOUR[c] for g, c in GRADE_COLOUR.items()}

# Hyperlink fonts
_LINK_FONT     = Font(color="0563C1", underline="single")
_SUBTOTAL_LINK = Font(bold=True, color="0563C1", underline="single")
_GRANDTOT_LINK = Font(bold=True, color="FFFFFF", underline="single")

# ── Column headers ─────────────────────────────────────────────────────────────
_MAX_COL_WIDTH     = 60
_COL_WIDTH_PADDING = 4

_PIVOT_HEADERS = ["Assignment Group", "State", "PASS", "FAIL", "NA", "Total"]

_SUMMARY_HEADERS = [
    "Ticket Number", "Assignment Group", "State",
    "QC Status", "Grade", "Quality %", "Score", "Remarks",
    "Total Checks", "Passed", "Failed", "NA", "Failed Checks",
]

_DETAIL_HEADERS = [
    "Ticket Number", "Assignment Group", "State",
    "Check Name", "Check Status", "Mandatory",
    "Message", "Fix", "Priority", "Created On", "Resolved At",
]

# Column indices derived from header position so insertions stay correct
_COL_QC_STATUS = _SUMMARY_HEADERS.index("QC Status") + 1   # 4
_COL_GRADE     = _SUMMARY_HEADERS.index("Grade") + 1        # 5
_COL_FAILED    = _SUMMARY_HEADERS.index("Failed") + 1       # 11


# ── Public API ─────────────────────────────────────────────────────────────────

def build(records: list[dict]) -> bytes | None:
    if not records:
        return None

    wb = Workbook()

    # Pre-compute where each (group, state) and each group first appears in Details.
    # Details header is row 1, data starts at row 2.
    pair_anchor: dict[tuple, int] = {}
    group_anchor: dict[str, int] = {}
    for i, r in enumerate(records):
        row_num = i + 2
        key = (r.get("assignment_group", ""), r.get("state", ""))
        grp = r.get("assignment_group", "")
        pair_anchor.setdefault(key, row_num)
        group_anchor.setdefault(grp, row_num)

    incident_status: dict[str, str] = {}
    for r in records:
        tn = r.get("ticket_number", "")
        if tn and tn not in incident_status:
            failed = r.get("summary_failed") or 0
            incident_status[tn] = "Failure" if int(failed) > 0 else "Success"

    ws_pivot = wb.active
    ws_pivot.title = "Pivot"
    _build_pivot(ws_pivot, records, pair_anchor, group_anchor)

    ws_summary = wb.create_sheet("Summary")
    _build_summary(ws_summary, records, incident_status)

    ws_details = wb.create_sheet("Details")
    _build_details(ws_details, records)

    buffer = io.BytesIO()
    wb.save(buffer)

    ticket_count = len({r.get("ticket_number") for r in records})
    logger.info("Excel report built: %d tickets, %d check rows", ticket_count, len(records))
    return buffer.getvalue()


# ── Sheet builders ─────────────────────────────────────────────────────────────

def _build_pivot(
    ws,
    records: list[dict],
    pair_anchor: dict[tuple, int],
    group_anchor: dict[str, int],
) -> None:
    agg: dict[tuple, dict] = defaultdict(lambda: {PASS: 0, FAIL: 0, NA: 0})
    for r in records:
        key = (r.get("assignment_group", ""), r.get("state", ""))
        status = r.get("check_status", "")
        if status in (PASS, FAIL, NA):
            agg[key][status] += 1

    sorted_keys = sorted(agg.keys())
    _write_header(ws, _PIVOT_HEADERS)

    grand_pass = grand_fail = grand_na = 0
    current_group = None
    group_pass = group_fail = group_na = 0

    for group, state in sorted_keys:
        if current_group is not None and group != current_group:
            _pivot_subtotal(ws, current_group, group_pass, group_fail, group_na,
                            group_anchor.get(current_group, 2))
            grand_pass += group_pass
            grand_fail += group_fail
            grand_na   += group_na
            group_pass = group_fail = group_na = 0

        current_group = group
        passes = agg[(group, state)][PASS]
        fails  = agg[(group, state)][FAIL]
        nas    = agg[(group, state)][NA]
        group_pass += passes
        group_fail += fails
        group_na   += nas

        ws.append([group, state, passes, fails, nas, passes + fails + nas])
        row = ws.max_row
        dest = pair_anchor.get((group, state), 2)

        for col, font in ((1, _LINK_FONT), (2, _LINK_FONT)):
            cell = ws.cell(row=row, column=col)
            cell.hyperlink = f"#Details!A{dest}"
            cell.font = font

        if passes > 0:
            ws.cell(row=row, column=3).fill = _PASS_FILL
        if fails > 0:
            ws.cell(row=row, column=4).fill = _FAIL_FILL
        if nas > 0:
            ws.cell(row=row, column=5).fill = _NA_FILL

    if current_group is not None:
        _pivot_subtotal(ws, current_group, group_pass, group_fail, group_na,
                        group_anchor.get(current_group, 2))
        grand_pass += group_pass
        grand_fail += group_fail
        grand_na   += group_na

    _pivot_grand_total(ws, grand_pass, grand_fail, grand_na)
    _finalise(ws)


def _pivot_subtotal(ws, group: str, passes: int, fails: int, nas: int, dest_row: int) -> None:
    ws.append([group, "Subtotal", passes, fails, nas, passes + fails + nas])
    row = ws.max_row
    for col in range(1, 7):
        ws.cell(row=row, column=col).fill = _SUBTOTAL_FILL
    for col, font in ((1, _SUBTOTAL_LINK), (2, _SUBTOTAL_FONT)):
        cell = ws.cell(row=row, column=col)
        cell.hyperlink = f"#Details!A{dest_row}"
        cell.font = font
    for col in range(3, 7):
        ws.cell(row=row, column=col).font = _SUBTOTAL_FONT


def _pivot_grand_total(ws, passes: int, fails: int, nas: int) -> None:
    ws.append(["Grand Total", "", passes, fails, nas, passes + fails + nas])
    row = ws.max_row
    for col in range(1, 7):
        cell = ws.cell(row=row, column=col)
        cell.fill = _GRANDTOT_FILL
        cell.font = _GRANDTOT_FONT
    cell = ws.cell(row=row, column=1)
    cell.hyperlink = "#Details!A2"
    cell.font = _GRANDTOT_LINK


def _build_summary(ws, records: list[dict], incident_status: dict[str, str]) -> None:
    tickets: dict[str, dict] = {}
    for r in records:
        tn = r.get("ticket_number", "")
        if tn not in tickets:
            tickets[tn] = {
                "ticket_number":    r.get("ticket_number"),
                "ticket_url":       r.get("ticket_url"),
                "assignment_group": r.get("assignment_group"),
                "state":            r.get("state"),
                "ticket_status":    incident_status.get(tn, ""),
                "grade":            r.get("grade"),
                "quality_pct":      r.get("quality_pct"),
                "obtained_score":   r.get("obtained_score"),
                "max_score":        r.get("max_score"),
                "remarks":          r.get("remarks"),
                "summary_total":    r.get("summary_total"),
                "summary_passed":   r.get("summary_passed"),
                "summary_failed":   r.get("summary_failed"),
                "summary_na":       r.get("summary_na"),
                "failed_checks":    [],
            }
        if r.get("check_status") == "FAIL":
            check = r.get("check_name") or r.get("identifier") or ""
            if check:
                tickets[tn]["failed_checks"].append(check)

    _write_header(ws, _SUMMARY_HEADERS)

    for data in tickets.values():
        obtained = data["obtained_score"]
        maximum  = data["max_score"]
        score_str   = f"{obtained} / {maximum}" if obtained is not None and maximum is not None else ""
        quality_str = f"{data['quality_pct']:.1f}%" if data["quality_pct"] is not None else ""

        ws.append([
            data["ticket_number"],
            data["assignment_group"],
            data["state"],
            data["ticket_status"],
            data["grade"],
            quality_str,
            score_str,
            data["remarks"],
            data["summary_total"],
            data["summary_passed"],
            data["summary_failed"],
            data["summary_na"],
            ", ".join(data["failed_checks"]),
        ])
        row_idx = ws.max_row

        if data["ticket_url"]:
            cell = ws.cell(row=row_idx, column=1)
            cell.hyperlink = data["ticket_url"]
            cell.font = _LINK_FONT

        _colour_cell(ws.cell(row=row_idx, column=_COL_QC_STATUS), data["ticket_status"])

        grade = data["grade"]
        if grade and grade in _GRADE_FILLS:
            ws.cell(row=row_idx, column=_COL_GRADE).fill = _GRADE_FILLS[grade]

        if data["summary_failed"] and int(data["summary_failed"]) > 0:
            ws.cell(row=row_idx, column=_COL_FAILED).fill = _FAIL_FILL

    _finalise(ws)


def _build_details(ws, records: list[dict]) -> None:
    _write_header(ws, _DETAIL_HEADERS)

    for r in records:
        ws.append([
            r.get("ticket_number"),
            r.get("assignment_group"),
            r.get("state"),
            r.get("check_name"),
            r.get("check_status"),
            r.get("is_mandatory"),
            r.get("message"),
            r.get("fix"),
            r.get("priority"),
            r.get("created_on"),
            r.get("resolved_at"),
        ])
        _colour_cell(ws.cell(row=ws.max_row, column=5), r.get("check_status"))

    _finalise(ws)


# ── Helpers ────────────────────────────────────────────────────────────────────

def _write_header(ws, headers: list[str]) -> None:
    ws.append(headers)
    for cell in ws[1]:
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center")


def _colour_cell(cell, status: str | None) -> None:
    if status in (PASS, SUCCESS):
        cell.fill = _PASS_FILL
    elif status in (FAIL, FAILURE):
        cell.fill = _FAIL_FILL
    elif status == NA:
        cell.fill = _NA_FILL


def _finalise(ws) -> None:
    ws.freeze_panes = "A2"
    for col in ws.columns:
        max_len = max((len(str(cell.value or "")) for cell in col), default=0)
        ws.column_dimensions[get_column_letter(col[0].column)].width = min(max_len + _COL_WIDTH_PADDING, _MAX_COL_WIDTH)
