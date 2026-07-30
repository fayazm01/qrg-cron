import json
import pytest
from models.job_config import JobConfig, VALID_STATUSES

_BASE_CTX = {
    "recipients": ["user@example.com"],
    "assignment_group": ["Network Ops"],
    "statuses": ["Open"],
}

_BASE_ROW = {
    "id": 1,
    "job_name": "test_job",
    "cron_expression": "0 8 * * 1",
    "enabled": True,
    "config_context": _BASE_CTX,
}


def _row(ctx_overrides=None, **row_overrides):
    ctx = {**_BASE_CTX, **(ctx_overrides or {})}
    return {**_BASE_ROW, "config_context": ctx, **row_overrides}


class TestJobConfigFromDbRow:
    def test_valid_row_creates_config(self):
        config = JobConfig.from_db_row(_row())
        assert config.id == 1
        assert config.job_name == "test_job"
        assert config.cron_expression == "0 8 * * 1"
        assert config.enabled is True

    def test_recipients_parsed_correctly(self):
        config = JobConfig.from_db_row(_row())
        assert config.recipients == ["user@example.com"]

    def test_assignment_groups_parsed_correctly(self):
        config = JobConfig.from_db_row(_row())
        assert config.assignment_groups == ["Network Ops"]

    def test_statuses_parsed_correctly(self):
        config = JobConfig.from_db_row(_row())
        assert config.statuses == ["Open"]

    def test_config_context_as_json_string(self):
        row = _row()
        row["config_context"] = json.dumps(row["config_context"])
        config = JobConfig.from_db_row(row)
        assert config.recipients == ["user@example.com"]
        assert config.assignment_groups == ["Network Ops"]

    def test_empty_recipients_raises(self):
        with pytest.raises(ValueError, match="recipients is empty"):
            JobConfig.from_db_row(_row(ctx_overrides={"recipients": []}))

    def test_invalid_email_no_at_raises(self):
        with pytest.raises(ValueError, match="Invalid recipient email"):
            JobConfig.from_db_row(_row(ctx_overrides={"recipients": ["notanemail"]}))

    def test_empty_assignment_groups_raises(self):
        with pytest.raises(ValueError, match="assignment_group is empty"):
            JobConfig.from_db_row(_row(ctx_overrides={"assignment_group": []}))

    def test_empty_statuses_raises(self):
        with pytest.raises(ValueError, match="statuses is empty"):
            JobConfig.from_db_row(_row(ctx_overrides={"statuses": []}))

    def test_invalid_status_raises(self):
        with pytest.raises(ValueError, match="Invalid statuses"):
            JobConfig.from_db_row(_row(ctx_overrides={"statuses": ["Deployed"]}))

    @pytest.mark.parametrize("status", sorted(VALID_STATUSES))
    def test_each_valid_status_accepted(self, status):
        config = JobConfig.from_db_row(_row(ctx_overrides={"statuses": [status]}))
        assert status in config.statuses

    def test_multiple_recipients_accepted(self):
        config = JobConfig.from_db_row(_row(ctx_overrides={"recipients": ["a@x.com", "b@x.com"]}))
        assert len(config.recipients) == 2

    def test_multiple_assignment_groups_accepted(self):
        config = JobConfig.from_db_row(_row(ctx_overrides={"assignment_group": ["Group A", "Group B"]}))
        assert len(config.assignment_groups) == 2

    def test_multiple_statuses_accepted(self):
        config = JobConfig.from_db_row(_row(ctx_overrides={"statuses": ["Open", "New"]}))
        assert len(config.statuses) == 2

    def test_mixed_valid_and_invalid_status_raises(self):
        with pytest.raises(ValueError, match="Invalid statuses"):
            JobConfig.from_db_row(_row(ctx_overrides={"statuses": ["Open", "Bogus"]}))

    def test_enabled_false_preserved(self):
        config = JobConfig.from_db_row(_row(enabled=False))
        assert config.enabled is False

    def test_bare_at_sign_email_rejected(self):
        with pytest.raises(ValueError, match="Invalid recipient email"):
            JobConfig.from_db_row(_row(ctx_overrides={"recipients": ["@"]}))

    def test_missing_domain_email_rejected(self):
        with pytest.raises(ValueError, match="Invalid recipient email"):
            JobConfig.from_db_row(_row(ctx_overrides={"recipients": ["a@"]}))

    def test_no_tld_email_rejected(self):
        with pytest.raises(ValueError, match="Invalid recipient email"):
            JobConfig.from_db_row(_row(ctx_overrides={"recipients": ["user@host"]}))

    def test_valid_email_with_subdomain_accepted(self):
        config = JobConfig.from_db_row(_row(ctx_overrides={"recipients": ["user@mail.example.com"]}))
        assert config.recipients == ["user@mail.example.com"]
