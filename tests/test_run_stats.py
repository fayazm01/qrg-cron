from datetime import datetime, timezone

import pytest

from jobs.qrg_job import RunStats, _compute_run_stats

_RUN_TIME = datetime(2024, 6, 1, 8, 0, 0, tzinfo=timezone.utc)
_JOB      = "test_job"
_PAIRS    = [("Group A", "Open")]


def _record(ticket="INC001", group="Group A", check_status="PASS", grade="B", quality=80.0, failed=0):
    return {
        "ticket_number":    ticket,
        "assignment_group": group,
        "check_status":     check_status,
        "grade":            grade,
        "quality_pct":      quality,
        "summary_failed":   failed,
        "ticket_url":       f"https://example.com/{ticket}",
        "state":            "Open",
    }


class TestPassRate:
    def test_100_percent_when_all_pass(self):
        stats = _compute_run_stats(_JOB, _RUN_TIME, [], _PAIRS, [], api_success_total=5, api_ticket_total=5)
        assert stats.pass_rate == "100%"

    def test_zero_percent_when_none_pass(self):
        stats = _compute_run_stats(_JOB, _RUN_TIME, [], _PAIRS, [], api_success_total=0, api_ticket_total=5)
        assert stats.pass_rate == "0%"

    def test_na_when_no_tickets(self):
        stats = _compute_run_stats(_JOB, _RUN_TIME, [], _PAIRS, [], api_success_total=0, api_ticket_total=0)
        assert stats.pass_rate == "N/A"

    def test_partial_pass_rate(self):
        stats = _compute_run_stats(_JOB, _RUN_TIME, [], _PAIRS, [], api_success_total=3, api_ticket_total=4)
        assert stats.pass_rate == "75%"


class TestTicketCounts:
    def test_totals_and_failed(self):
        stats = _compute_run_stats(_JOB, _RUN_TIME, [], _PAIRS, [], api_success_total=6, api_ticket_total=10)
        assert stats.total_tickets  == 10
        assert stats.passed_tickets == 6
        assert stats.failed_tickets == 4

    def test_successful_pairs_count(self):
        stats = _compute_run_stats(
            _JOB, _RUN_TIME, [], _PAIRS,
            failed_pairs=[("Group A", "Open", "timeout")],
            api_success_total=0, api_ticket_total=0,
        )
        assert stats.successful_pairs == 0


class TestGrandTotals:
    def test_grand_pass_and_fail_from_records(self):
        records = [
            _record(check_status="PASS"),
            _record(check_status="PASS"),
            _record(check_status="FAIL"),
        ]
        stats = _compute_run_stats(_JOB, _RUN_TIME, records, _PAIRS, [], 0, 0)
        assert stats.grand_pass == 2
        assert stats.grand_fail == 1

    def test_grand_totals_zero_with_no_records(self):
        stats = _compute_run_stats(_JOB, _RUN_TIME, [], _PAIRS, [], 0, 0)
        assert stats.grand_pass == 0
        assert stats.grand_fail == 0


class TestGradeCounts:
    def test_grade_counts_deduplicate_tickets(self):
        records = [
            _record(ticket="INC001", grade="A"),
            _record(ticket="INC001", grade="A"),  # same ticket, second check — should count once
            _record(ticket="INC002", grade="B"),
        ]
        stats = _compute_run_stats(_JOB, _RUN_TIME, records, _PAIRS, [], 0, 0)
        assert stats.grading_stats["grade_counts"].get("A") == 1
        assert stats.grading_stats["grade_counts"].get("B") == 1

    def test_grade_counts_when_no_grade(self):
        records = [_record(grade=None)]
        stats = _compute_run_stats(_JOB, _RUN_TIME, records, _PAIRS, [], 0, 0)
        assert stats.grading_stats["grade_counts"] == {}


class TestAvgQuality:
    def test_avg_quality_computed_correctly(self):
        records = [
            _record(ticket="INC001", quality=80.0),
            _record(ticket="INC001", quality=80.0),  # dupe — counted once
            _record(ticket="INC002", quality=60.0),
        ]
        stats = _compute_run_stats(_JOB, _RUN_TIME, records, _PAIRS, [], 0, 0)
        assert stats.grading_stats["avg_quality"] == pytest.approx(70.0)

    def test_avg_quality_none_when_no_records(self):
        stats = _compute_run_stats(_JOB, _RUN_TIME, [], _PAIRS, [], 0, 0)
        assert stats.grading_stats["avg_quality"] is None

    def test_group_avg_quality_per_group(self):
        records = [
            _record(ticket="INC001", group="Group A", quality=100.0),
            _record(ticket="INC002", group="Group B", quality=50.0),
        ]
        stats = _compute_run_stats(_JOB, _RUN_TIME, records, _PAIRS, [], 0, 0)
        gq = stats.grading_stats["group_avg_quality"]
        assert gq["Group A"] == pytest.approx(100.0)
        assert gq["Group B"] == pytest.approx(50.0)


class TestGroupStats:
    def test_group_stats_counts_per_group(self):
        records = [
            _record(ticket="INC001", group="Group A", check_status="PASS"),
            _record(ticket="INC001", group="Group A", check_status="FAIL"),
            _record(ticket="INC002", group="Group B", check_status="PASS"),
        ]
        stats = _compute_run_stats(_JOB, _RUN_TIME, records, _PAIRS, [], 0, 0)
        assert stats.group_stats["Group A"]["PASS"] == 1
        assert stats.group_stats["Group A"]["FAIL"] == 1
        assert stats.group_stats["Group B"]["PASS"] == 1


class TestRunStatsFields:
    def test_run_ts_format(self):
        stats = _compute_run_stats(_JOB, _RUN_TIME, [], _PAIRS, [], 0, 0)
        assert stats.run_ts == "2024-06-01 08:00:00"

    def test_job_name_preserved(self):
        stats = _compute_run_stats("my_job", _RUN_TIME, [], _PAIRS, [], 0, 0)
        assert stats.job_name == "my_job"

    def test_pairs_and_failed_pairs_stored(self):
        failed = [("Group A", "Open", "timeout")]
        stats = _compute_run_stats(_JOB, _RUN_TIME, [], _PAIRS, failed, 0, 0)
        assert stats.pairs == _PAIRS
        assert stats.failed_pairs == failed
