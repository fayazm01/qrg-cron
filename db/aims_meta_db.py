import json
import os
import logging
from contextlib import contextmanager
from datetime import datetime

import psycopg2
import psycopg2.extras
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger(__name__)


class AIMSMetaDB:
    DB_CONFIG = {
        "host": os.getenv("DB_HOST"),
        "port": int(os.getenv("DB_PORT", "5432")),
        "database": os.getenv("DB_DATABASE"),
        "user": os.getenv("DB_USER"),
        "password": os.getenv("DB_PASSWORD"),
        "options": os.getenv("DB_OPTIONS") or None,
    }

    @contextmanager
    def get_connection(self):
        conn = None
        try:
            conn = psycopg2.connect(**self.DB_CONFIG)
            yield conn
        except psycopg2.Error as e:
            logger.error("Database connection error: %s", e)
            raise
        finally:
            if conn:
                conn.close()

    def get_all_enabled_jobs(self) -> list[dict]:
        with self.get_connection() as conn:
            cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            cursor.execute(
                """
                SELECT id, job_name, job_type, cron_expression, enabled, config_context
                FROM aims_meta.qrg_job_configs
                WHERE enabled = TRUE
                """
            )
            rows = cursor.fetchall()
            cursor.close()
            logger.info("Fetched %d enabled job(s) from DB", len(rows))
            return [dict(r) for r in rows]

    def get_job_by_id(self, job_id: int) -> dict | None:
        with self.get_connection() as conn:
            cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            cursor.execute(
                """
                SELECT id, job_name, job_type, cron_expression, enabled, config_context
                FROM aims_meta.qrg_job_configs
                WHERE id = %s
                """,
                (job_id,),
            )
            row = cursor.fetchone()
            cursor.close()
            return dict(row) if row else None

    def update_run_timestamps(
        self, job_id: int, last_run_at: datetime, next_run_at: datetime
    ) -> None:
        try:
            with self.get_connection() as conn:
                cursor = conn.cursor()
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
                cursor.close()
            logger.info("event=DB_UPDATED job_id=%d", job_id)
        except Exception as e:
            logger.error("event=DB_UPDATE_FAILED job_id=%d error=%s", job_id, e)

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
                cursor = conn.cursor()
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
                        0,
                        json.dumps(payload),
                        error_message,
                        "system",
                    ),
                )
                conn.commit()
                cursor.close()
            logger.info("event=JOB_RUN_LOGGED job_id=%s status=%s", job_id, status)
        except Exception as e:
            logger.error("event=JOB_RUN_LOG_FAILED job_id=%s error=%s", job_id, e)
