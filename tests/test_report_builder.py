import io
import pytest
from openpyxl import load_workbook
from builders.report_builder import build


def _record(
    ticket_number="INC001",
    ticket_url="https://example.com/INC001",
    assignment_group="Network Ops",
    state="Open",
    check_name="Check A",
    check_status="PASS",
    grade="B",
    quality_pct=80.0,
    summary_failed=1,
):
    return {
        "ticket_number": ticket_number,
        "ticket_url": ticket_url,
        "assignment_group": assignment_group,
        "state": state,
        "summary_passed": 3,
        "summary_failed": summary_failed,
        "summary_na": 0,
        "summary_warnings": 0,
        "summary_total": 4,
        "obtained_score": 8,
        "max_score": 10,
        "quality_pct": quality_pct,
        "grade": grade,
        "remarks": "Good",
        "identifier": "CHK001",
        "check_name": check_name,
        "check_status": check_status,
        "is_mandatory": True,
        "message": "OK",
        "fix": "NA",
        "priority": "NA",
        "created_on": "2024-01-01",
        "resolved_at": "NA",
    }


def _load(records):
    return load_workbook(io.BytesIO(build(records)))


class TestBuild:
    def test_empty_records_returns_none(self):
        assert build([]) is None

    def test_returns_bytes(self):
        result = build([_record()])
        assert isinstance(result, bytes)
        assert len(result) > 0

    def test_workbook_has_three_sheets(self):
        wb = _load([_record()])
        assert wb.sheetnames == ["Pivot", "Summary", "Details"]

    def test_summary_deduplicates_tickets(self):
        records = [
            _record("INC001", check_name="Check A"),
            _record("INC001", check_name="Check B"),
            _record("INC002", ticket_url=None),
        ]
        ws = _load(records)["Summary"]
        assert ws.max_row == 3  # 1 header + 2 unique tickets

    def test_details_has_one_row_per_record(self):
        records = [_record("INC001"), _record("INC001", check_name="Check B"), _record("INC002")]
        ws = _load(records)["Details"]
        assert ws.max_row == 4  # 1 header + 3 records

    def test_ticket_with_url_has_hyperlink(self):
        ws = _load([_record(ticket_url="https://example.com/INC001")])["Summary"]
        assert ws.cell(row=2, column=1).hyperlink is not None

    def test_ticket_without_url_has_no_hyperlink(self):
        ws = _load([_record(ticket_url=None)])["Summary"]
        assert ws.cell(row=2, column=1).hyperlink is None

    def test_grade_b_gets_pass_fill(self):
        ws = _load([_record(grade="B")])["Summary"]
        rgb = ws.cell(row=2, column=5).fill.fgColor.rgb
        assert "C6EFCE" in rgb

    def test_grade_d_gets_fail_fill(self):
        ws = _load([_record(grade="D")])["Summary"]
        rgb = ws.cell(row=2, column=5).fill.fgColor.rgb
        assert "FFC7CE" in rgb

    def test_grade_c_gets_warn_fill(self):
        ws = _load([_record(grade="C")])["Summary"]
        rgb = ws.cell(row=2, column=5).fill.fgColor.rgb
        assert "FFEB9C" in rgb

    def test_unknown_grade_has_no_fill(self):
        ws = _load([_record(grade=None)])["Summary"]
        fill = ws.cell(row=2, column=5).fill
        assert fill.fill_type in (None, "none")

    def test_failed_summary_count_cell_gets_fail_fill(self):
        ws = _load([_record(summary_failed=2)])["Summary"]
        rgb = ws.cell(row=2, column=11).fill.fgColor.rgb
        assert "FFC7CE" in rgb

    def test_pivot_header_row_is_correct(self):
        ws = _load([_record()])["Pivot"]
        assert ws.cell(row=1, column=1).value == "Assignment Group"
        assert ws.cell(row=1, column=3).value == "PASS"

    def test_pivot_aggregates_check_statuses(self):
        records = [
            _record(check_status="PASS"),
            _record(check_status="FAIL"),
            _record(check_status="FAIL"),
        ]
        ws = _load(records)["Pivot"]
        # Row 2 is the data row for (Network Ops, Open)
        assert ws.cell(row=2, column=3).value == 1  # PASS count
        assert ws.cell(row=2, column=4).value == 2  # FAIL count

    def test_details_header_row_is_correct(self):
        ws = _load([_record()])["Details"]
        assert ws.cell(row=1, column=1).value == "Ticket Number"
        assert ws.cell(row=1, column=4).value == "Check Name"

    def test_freeze_panes_set_on_all_sheets(self):
        wb = _load([_record()])
        for sheet_name in ["Pivot", "Summary", "Details"]:
            assert wb[sheet_name].freeze_panes == "A2"
