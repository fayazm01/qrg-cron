import logging
from datetime import datetime, timezone

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from croniter import croniter

from db.aims_meta_db import AIMSMetaDB
from jobs import qrg_job
from models.job_config import JobConfig

logger = logging.getLogger(__name__)

_MISFIRE_GRACE_SECONDS = 60
_UNKNOWN_JOB_NAME      = "<unknown>"


def register_jobs(scheduler: BlockingScheduler, db: AIMSMetaDB) -> int:
    rows = db.get_all_enabled_jobs()

    if not rows:
        logger.warning("No enabled jobs found in DB. Scheduler will start with no jobs.")
        return 0

    count = 0
    for row in rows:
        job_name = row.get("job_name", _UNKNOWN_JOB_NAME)
        try:
            config = JobConfig.from_db_row(row)
            trigger = CronTrigger.from_crontab(config.cron_expression)
            scheduler.add_job(
                func=qrg_job.execute,
                trigger=trigger,
                args=[config.id],
                id=config.job_name,
                name=config.job_name,
                replace_existing=True,
                misfire_grace_time=_MISFIRE_GRACE_SECONDS,
            )
            if scheduler.get_job(config.job_name):
                logger.warning("event=JOB_DUPLICATE job=%s — already registered, replaced", config.job_name)
            next_run = croniter(config.cron_expression, datetime.now(timezone.utc)).get_next(datetime)
            logger.info(
                "Registered job=%s cron=%r — next run at %s",
                config.job_name,
                config.cron_expression,
                next_run.strftime("%Y-%m-%d %H:%M UTC"),
            )
            count += 1
        except ValueError as e:
            logger.warning("Skipping job=%s — invalid config: %s", job_name, e)
        except Exception as e:
            logger.error("Failed to register job=%s error=%s", job_name, e)

    logger.info("Registered %d / %d job(s)", count, len(rows))
    return count
