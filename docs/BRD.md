# Business Requirements Document (BRD)
## QRG Cron System

| Field | Value |
|-------|-------|
| Document Version | 1.0 |
| Date | 2026-07-20 |
| Status | Draft for Review |
| Author | QRG Platform Team |

---

## 1. Business Context

The Quality Review Group (QRG) is responsible for auditing ServiceNow tickets across multiple assignment groups to ensure service quality standards are met. Today this review process is manual — analysts query ServiceNow, apply quality criteria, compile results, and distribute reports. This is time-consuming, inconsistent, and not scalable as the number of assignment groups grows.

---

## 2. Business Problem

There is no automated mechanism to:

- Periodically trigger quality checks on ServiceNow incident queues
- Deliver structured quality reports to the right stakeholders on a defined schedule
- Support different schedules and scopes for different teams independently

---

## 3. Business Objectives

| ID | Objective |
|----|-----------|
| BO-001 | Automate recurring quality checks on ServiceNow incident queues |
| BO-002 | Eliminate manual effort in generating and distributing QRG reports |
| BO-003 | Enable different teams to receive targeted reports on their own schedule |
| BO-004 | Provide a configurable, centrally managed scheduling system |
| BO-005 | Ensure the system is resilient — partial failures must not block report delivery |

---

## 4. Stakeholders

| Role | Responsibility |
|------|----------------|
| QRG Analysts | Define quality rules; consume reports |
| Assignment Group Owners | Receive email reports; act on findings |
| Platform / DevOps Team | Own and operate the cron service |
| Database Administrator | Manage `aims_meta.qrg_job_configs` table |

---

## 5. Business Requirements

| ID | Requirement | Priority |
|----|-------------|----------|
| BR-001 | The system must execute quality checks on a configurable cron schedule | Must Have |
| BR-002 | Each scheduled job must target one or more ServiceNow assignment groups | Must Have |
| BR-003 | Each job must be configurable to check specific ticket statuses | Must Have |
| BR-004 | Quality check results must be delivered as a CSV via email | Must Have |
| BR-005 | Each job must have its own recipient list | Must Have |
| BR-006 | Schedule and configuration changes must not require code deployments | Must Have |
| BR-007 | Failures in individual API calls must not prevent delivery of partial results | Must Have |
| BR-008 | All job executions must be logged for audit and debugging | Must Have |
| BR-009 | Jobs can be enabled or disabled without deleting configuration | Should Have |

---

## 6. Assumptions

- The custom Quality Check API is available and stable in the target environment.
- The `aims_meta.qrg_job_configs` table already exists in the PostgreSQL database.
- An SMTP relay is available and reachable from the deployment host.
- ServiceNow ticket statuses in scope are: `New`, `Open`, `In Progress`, `On Hold`, `Resolved`, `Closed`.

---

## 7. Constraints

- The solution must be written in Python.
- Scheduling must use APScheduler (self-hosted, no OS-level cron dependency).
- No UI is required for v1; configuration is managed directly in the database.

---

## 8. Out of Scope (v1)

- A UI or dashboard for managing cron configurations
- Real-time or event-driven triggers (all scheduling is time-based)
- Modifying or writing back to ServiceNow
- Historical report archival beyond application logs
- Dynamic job reload without service restart
