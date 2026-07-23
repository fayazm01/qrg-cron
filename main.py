import logging
import sys

from apscheduler.schedulers.blocking import BlockingScheduler

from utils.logger import configure_logging

configure_logging()
logger = logging.getLogger(__name__)


def main() -> None:
    logger.info("QRG Cron Service starting")

    # Deferred imports so logging is configured before any module-level code runs
    from db.aims_meta_db import AIMSMetaDB
    from scheduler.loader import register_jobs

    db = AIMSMetaDB()
    scheduler = BlockingScheduler()

    try:
        registered = register_jobs(scheduler, db)
    except Exception as e:
        logger.critical("Failed to load jobs from DB: %s — service cannot start", e)
        sys.exit(1)

    logger.info("Scheduler starting with %d registered job(s)", registered)

    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("QRG Cron Service stopped")


if __name__ == "__main__":
    main()
