import os
import logging
import urllib3

import requests
from dotenv import load_dotenv

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

load_dotenv()
logger = logging.getLogger(__name__)


class QCApiClient:
    def __init__(self) -> None:
        self.base_url = os.getenv("QC_API_BASE_URL", "").rstrip("/")
        self.timeout = int(os.getenv("QC_API_TIMEOUT", "30"))

    def call(self, assignment_group: str, status: str) -> list[dict]:
        payload = {
            "incident_numbers": [],
            "assignment_group": assignment_group,
            "start_date": None,
            "end_date": None,
            "state": status,
            "created_by": "system",
            "requestor_email": None,
        }

        logger.info(
            "event=API_CALL assignment_group=%r status=%r payload=%s",
            assignment_group, status, payload,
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
            raise TimeoutError(
                f"Request timed out after {self.timeout}s "
                f"for ({assignment_group!r}, {status!r})"
            )
        except requests.ConnectionError as e:
            raise ConnectionError(
                f"Connection error for ({assignment_group!r}, {status!r}): {e}"
            )
        except requests.HTTPError as e:
            raise RuntimeError(
                f"HTTP {e.response.status_code} for ({assignment_group!r}, {status!r}): "
                f"{e.response.text[:300]}"
            )

        try:
            data = response.json()
        except ValueError:
            raise ValueError(
                f"JSON decode failed for ({assignment_group!r}, {status!r}): "
                f"{response.text[:300]}"
            )

        if not isinstance(data, dict) or "results" not in data:
            raise ValueError(
                f"Unexpected response shape for ({assignment_group!r}, {status!r}): "
                f"{str(data)[:300]}"
            )

        logger.info(
            "event=API_RESPONSE assignment_group=%r status=%r total=%s success=%s failure=%s api_status=%r",
            assignment_group, status,
            data.get("total"), data.get("success_count"), data.get("failure_count"),
            data.get("status"),
        )

        return self._flatten(data, assignment_group, status)

    def _flatten(self, data: dict, assignment_group: str, status: str) -> list[dict]:
        rows = []
        for incident in data.get("results", []):
            base = {
                "incident_number":  incident.get("incident_number"),
                "assignment_group": incident.get("assignment_group"),
                "state":            status,
                "incident_status":  incident.get("status"),
                "summary_passed":   incident.get("summary", {}).get("Passed"),
                "summary_failed":   incident.get("summary", {}).get("Failed"),
                "summary_total":    incident.get("summary", {}).get("Total"),
            }
            for check in incident.get("results", []):
                details = check.get("details", {})
                rows.append({
                    **base,
                    "identifier":   check.get("identifier"),
                    "check_name":   check.get("check_name"),
                    "check_status": check.get("status"),
                    "is_mandatory": check.get("is_mandatory"),
                    "message":      check.get("message"),
                    "fix":          details.get("fix"),
                    "priority":     details.get("priority"),
                    "created_on":   details.get("created_on"),
                    "resolved_at":  details.get("resolved_at"),
                })
        return rows
