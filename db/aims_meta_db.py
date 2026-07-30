import json
import os
import logging
from contextlib import contextmanager
from datetime import datetime

import psycopg2
import psycopg2.extras

logger = logging.getLogger(__name__)

_JOB_COLUMNS        = "id, job_name, job_type, cron_expression, enabled, config_context"
_AUDIT_ACTOR        = "system"
_INITIAL_RETRY_COUNT = 0


class AIMSMetaDB:
    def __init__(self) -> None:
        self._db_config = {
            "host":     os.getenv("DB_HOST"),
            "port":     int(os.getenv("DB_PORT", "5432")),
            "database": os.getenv("DB_DATABASE"),
            "user":     os.getenv("DB_USER"),
            "password": os.getenv("DB_PASSWORD"),
            "options":  os.getenv("DB_OPTIONS") or None,
        }

    @contextmanager
    def get_connection(self):
        conn = None
        try:
            conn = psycopg2.connect(**self._db_config)
            yield conn
        except psycopg2.Error as e:
            logger.error("Database connection error: %s", e)
            raise
        finally:
            if conn:
                conn.close()

    def get_all_enabled_jobs(self) -> list[dict]:
        with self.get_connection() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cursor:
                cursor.execute(
                    f"SELECT {_JOB_COLUMNS} FROM aims_meta.qrg_job_configs WHERE enabled = TRUE"
                )
                rows = cursor.fetchall()
        logger.info("Fetched %d enabled job(s) from DB", len(rows))
        return [dict(r) for r in rows]

    def get_job_by_id(self, job_id: int) -> dict | None:
        with self.get_connection() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cursor:
                cursor.execute(
                    f"SELECT {_JOB_COLUMNS} FROM aims_meta.qrg_job_configs WHERE id = %s",
                    (job_id,),
                )
                row = cursor.fetchone()
        return dict(row) if row else None

    def update_run_timestamps(
        self, job_id: int, last_run_at: datetime, next_run_at: datetime
    ) -> None:
        with self.get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE aims_meta.qrg_job_configs
                    SET last_run_at = %s,
                        next_run_at = %s,
                        updated_at  = NOW()
                    WHERE id = %s
                    """,
                    (last_run_at, next_run_at, job_id),
                )
                conn.commit()
        logger.info("event=DB_UPDATED job_id=%d", job_id)

    def insert_job_run(
        self,
        job_id: str,
        config_id: int,
        status: str,
        scheduled_at: datetime,
        started_at: datetime,
        completed_at: datetime,
        payload: dict,
        error_message: str | None,
    ) -> None:
        try:
            with self.get_connection() as conn:
                with conn.cursor() as cursor:
                    cursor.execute(
                        """
                        INSERT INTO aims_meta.qrg_cron_jobs (
                            job_id, config_id, status,
                            scheduled_at, started_at, completed_at,
                            retry_count, payload, error_message,
                            created_by, created_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
                        """,
                        (
                            job_id, config_id, status,
                            scheduled_at, started_at, completed_at,
                            _INITIAL_RETRY_COUNT,
                            json.dumps(payload),
                            error_message,
                            _AUDIT_ACTOR,
                        ),
                    )
                    conn.commit()
            logger.info("event=JOB_RUN_LOGGED job_id=%s status=%s", job_id, status)
        except Exception as e:
            logger.error("event=JOB_RUN_LOG_FAILED job_id=%s error=%s", job_id, e)
