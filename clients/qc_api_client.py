import os
import logging
import urllib3

import requests

from constants import SUCCESS

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
logger = logging.getLogger(__name__)

_MAX_ERROR_PREVIEW       = 300
_DEFAULT_TIMEOUT_SECONDS = 60


class ApiCallError(Exception):
    pass


class QCApiClient:
    def __init__(self) -> None:
        self.base_url = os.getenv("QC_API_BASE_URL", "").rstrip("/")
        self.timeout  = int(os.getenv("QC_API_TIMEOUT", str(_DEFAULT_TIMEOUT_SECONDS)))

    def call(self, assignment_group: str, state: str) -> tuple[list[dict], int, int]:
        if not assignment_group or not state:
            raise ValueError(
                f"assignment_group and state must be non-empty strings, "
                f"got {assignment_group!r} and {state!r}"
            )

        payload = {"assignment_group": assignment_group, "state": state}
        logger.info(
            "event=API_CALL assignment_group=%r state=%r payload=%s",
            assignment_group, state, payload,
        )

        try:
            response = requests.post(
                self.base_url,
                json=payload,
                headers={"Content-Type": "application/json"},
                timeout=self.timeout,
                verify=False,
            )
            response.raise_for_status()
        except requests.Timeout:
            raise ApiCallError(
                f"Request timed out after {self.timeout}s for {assignment_group!r}"
            )
        except requests.ConnectionError as e:
            raise ApiCallError(f"Connection error for {assignment_group!r}: {e}")
        except requests.HTTPError as e:
            raise ApiCallError(
                f"HTTP {e.response.status_code} for {assignment_group!r}: "
                f"{e.response.text[:_MAX_ERROR_PREVIEW]}"
            )

        try:
            data = response.json()
        except ValueError:
            raise ApiCallError(
                f"JSON decode failed for {assignment_group!r}: "
                f"{response.text[:_MAX_ERROR_PREVIEW]}"
            )

        if not isinstance(data, dict) or "results" not in data:
            raise ApiCallError(
                f"Unexpected response shape for {assignment_group!r}: "
                f"{str(data)[:_MAX_ERROR_PREVIEW]}"
            )

        logger.info(
            "event=API_RESPONSE assignment_group=%r state=%r total=%s success=%s failure=%s api_status=%r",
            assignment_group, state,
            data.get("total"), data.get("success_count"), data.get("failure_count"),
            data.get("status"),
        )

        rows = self._flatten(data, assignment_group, state)
        return rows, data.get("success_count", 0), data.get("total", 0)

    def _flatten(self, data: dict, assignment_group: str, state: str) -> list[dict]:
        rows = []
        for ticket in data.get("results", []):
            if ticket.get("status") != SUCCESS:
                logger.warning(
                    "event=TICKET_SKIPPED assignment_group=%r ticket=%r eval_status=%r",
                    assignment_group, ticket.get("ticket_number"), ticket.get("status"),
                )
                continue
            grading = ticket.get("grading", {})
            summary = ticket.get("summary", {})
            base = {
                "ticket_number":     ticket.get("ticket_number"),
                "ticket_url":        ticket.get("ticket_url"),
                "assignment_group":  ticket.get("assignment_group") or assignment_group,
                "state":             ticket.get("state"),
                "summary_passed":    summary.get("Passed"),
                "summary_failed":    summary.get("Failed"),
                "summary_na":        summary.get("NA"),
                "summary_warnings":  summary.get("Passed with warnings"),
                "summary_total":     summary.get("Total"),
                "obtained_score":    grading.get("Obtained Score"),
                "max_score":         grading.get("Maximum Score"),
                "quality_pct":       grading.get("Quality Percentage"),
                "grade":             grading.get("Grade"),
                "remarks":           grading.get("Remarks"),
            }
            for check in ticket.get("results", []):
                details = check.get("details", {})
                rows.append({
                    **base,
                    "identifier":   check.get("identifier"),
                    "check_name":   check.get("check_name"),
                    "check_status": check.get("status"),
                    "is_mandatory": check.get("is_mandatory"),
                    "message":      check.get("message"),
                    "fix":          details.get("fix", "NA"),
                    "priority":     details.get("priority", "NA"),
                    "created_on":   details.get("created_on", "NA"),
                    "resolved_at":  details.get("resolved_at", "NA"),
                })
        return rows
