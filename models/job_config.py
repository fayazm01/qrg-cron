from __future__ import annotations
from dataclasses import dataclass
import json
import logging
import re

logger = logging.getLogger(__name__)

VALID_STATUSES = frozenset({"New", "Open", "In Progress", "On Hold", "Resolved", "Closed"})


@dataclass
class JobConfig:
    id: int
    job_name: str
    cron_expression: str
    enabled: bool
    recipients: list[str]
    assignment_groups: list[str]
    statuses: list[str]

    @classmethod
    def from_db_row(cls, row: dict) -> JobConfig:
        ctx = row["config_context"]
        if isinstance(ctx, str):
            ctx = json.loads(ctx)

        config = cls(
            id=row["id"],
            job_name=row["job_name"],
            cron_expression=row["cron_expression"],
            enabled=row["enabled"],
            recipients=ctx.get("recipients", []),
            assignment_groups=ctx.get("assignment_group", []),
            statuses=ctx.get("statuses", []),
        )
        config._validate()
        return config

    def _validate(self) -> None:
        if not self.recipients:
            raise ValueError("recipients is empty")
        for addr in self.recipients:
            if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", addr):
                raise ValueError(f"Invalid recipient email: {addr!r}")
        if not self.assignment_groups:
            raise ValueError("assignment_group is empty")
        if not self.statuses:
            raise ValueError("statuses is empty")
        invalid = set(self.statuses) - VALID_STATUSES
        if invalid:
            raise ValueError(f"Invalid statuses {invalid}. Allowed: {VALID_STATUSES}")
