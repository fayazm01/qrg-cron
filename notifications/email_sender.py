import os
import smtplib
import logging
from email.message import EmailMessage

from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger(__name__)


def send_email(
    receivers: list[str],
    subject: str,
    body: str,
    html_body: str | None = None,
) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = os.getenv("SMTP_SENDER")
    msg["To"] = ",".join(receivers)
    msg.set_content(body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")

    _send(msg, receivers)


def send_email_with_attachment(
    receivers: list[str],
    subject: str,
    body: str,
    attachment_bytes: bytes,
    attachment_filename: str,
    html_body: str | None = None,
) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = os.getenv("SMTP_SENDER")
    msg["To"] = ",".join(receivers)
    msg.set_content(body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")
    msg.add_attachment(
        attachment_bytes,
        maintype="application",
        subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=attachment_filename,
    )

    _send(msg, receivers, attachment=attachment_filename)


def _send(msg: EmailMessage, receivers: list[str], attachment: str | None = None) -> None:
    try:
        with smtplib.SMTP(os.getenv("SMTP_HOST"), int(os.getenv("SMTP_PORT", "587"))) as server:
            server.starttls()
            server.send_message(msg)

        if attachment:
            logger.info("event=EMAIL_SENT receivers=%s attachment=%s", receivers, attachment)
        else:
            logger.info("event=EMAIL_SENT receivers=%s", receivers)

    except Exception:
        logger.exception("event=EMAIL_FAILED receivers=%s", receivers)
        raise
