import logging
import pytest
from clients.qc_api_client import QCApiClient

GROUP = "Network Ops"
STATE = "Open"


@pytest.fixture
def client():
    return QCApiClient()


def _ticket(status="Success", checks=None, assignment_group=GROUP):
    return {
        "ticket_number": "INC001",
        "ticket_url": "https://example.com/INC001",
        "assignment_group": assignment_group,
        "state": STATE,
        "status": status,
        "grading": {
            "Obtained Score": 8,
            "Maximum Score": 10,
            "Quality Percentage": 80.0,
            "Grade": "B",
            "Remarks": "Good",
        },
        "summary": {
            "Passed": 3,
            "Failed": 1,
            "NA": 0,
            "Passed with warnings": 0,
            "Total": 4,
        },
        "results": checks if checks is not None else [],
    }


def _check(status="PASS", name="Check A", has_details=True):
    return {
        "identifier": "CHK001",
        "check_name": name,
        "status": status,
        "is_mandatory": True,
        "message": "OK",
        "details": (
            {"fix": "restart", "priority": "High", "created_on": "2024-01-01", "resolved_at": "2024-01-02"}
            if has_details
            else {}
        ),
    }


class TestFlatten:
    def test_happy_path_two_checks_returns_two_rows(self, client):
        data = {"results": [_ticket(checks=[_check("PASS", "Check A"), _check("FAIL", "Check B")])]}
        rows = client._flatten(data, GROUP, STATE)
        assert len(rows) == 2

    def test_shared_ticket_fields_on_each_row(self, client):
        data = {"results": [_ticket(checks=[_check()])]}
        rows = client._flatten(data, GROUP, STATE)
        row = rows[0]
        assert row["ticket_number"] == "INC001"
        assert row["grade"] == "B"
        assert row["quality_pct"] == 80.0
        assert row["summary_passed"] == 3
        assert row["summary_failed"] == 1

    def test_check_fields_extracted(self, client):
        data = {"results": [_ticket(checks=[_check("FAIL", "Priority Check")])]}
        rows = client._flatten(data, GROUP, STATE)
        row = rows[0]
        assert row["check_name"] == "Priority Check"
        assert row["check_status"] == "FAIL"
        assert row["is_mandatory"] is True
        assert row["fix"] == "restart"
        assert row["priority"] == "High"

    def test_non_success_ticket_is_skipped(self, client):
        data = {"results": [_ticket(status="Failure", checks=[_check()])]}
        rows = client._flatten(data, GROUP, STATE)
        assert rows == []

    def test_non_success_ticket_logs_warning(self, client, caplog):
        data = {"results": [_ticket(status="Failure", checks=[_check()])]}
        with caplog.at_level(logging.WARNING, logger="clients.qc_api_client"):
            client._flatten(data, GROUP, STATE)
        assert "TICKET_SKIPPED" in caplog.text

    def test_empty_results_returns_empty_list(self, client):
        rows = client._flatten({"results": []}, GROUP, STATE)
        assert rows == []

    def test_missing_details_defaults_to_na(self, client):
        data = {"results": [_ticket(checks=[_check(has_details=False)])]}
        rows = client._flatten(data, GROUP, STATE)
        row = rows[0]
        assert row["fix"] == "NA"
        assert row["priority"] == "NA"
        assert row["created_on"] == "NA"
        assert row["resolved_at"] == "NA"

    def test_assignment_group_fallback_when_empty(self, client):
        data = {"results": [_ticket(checks=[_check()], assignment_group="")]}
        rows = client._flatten(data, GROUP, STATE)
        assert rows[0]["assignment_group"] == GROUP

    def test_assignment_group_fallback_when_none(self, client):
        data = {"results": [_ticket(checks=[_check()], assignment_group=None)]}
        rows = client._flatten(data, GROUP, STATE)
        assert rows[0]["assignment_group"] == GROUP

    def test_mixed_skip_and_success(self, client):
        success_ticket = {**_ticket(status="Success", checks=[_check()]), "ticket_number": "INC002"}
        data = {"results": [_ticket(status="Failure"), success_ticket]}
        rows = client._flatten(data, GROUP, STATE)
        assert len(rows) == 1
        assert rows[0]["ticket_number"] == "INC002"

    def test_multiple_tickets_produces_all_rows(self, client):
        t1 = {**_ticket(status="Success", checks=[_check("PASS"), _check("FAIL", "B")]), "ticket_number": "INC001"}
        t2 = {**_ticket(status="Success", checks=[_check("PASS")]), "ticket_number": "INC002"}
        rows = client._flatten({"results": [t1, t2]}, GROUP, STATE)
        assert len(rows) == 3


class TestCallValidation:
    def test_empty_assignment_group_raises(self, client):
        with pytest.raises(ValueError, match="assignment_group"):
            client.call("", STATE)

    def test_empty_state_raises(self, client):
        with pytest.raises(ValueError, match="state"):
            client.call(GROUP, "")

    def test_none_assignment_group_raises(self, client):
        with pytest.raises(ValueError):
            client.call(None, STATE)

    def test_none_state_raises(self, client):
        with pytest.raises(ValueError):
            client.call(GROUP, None)
