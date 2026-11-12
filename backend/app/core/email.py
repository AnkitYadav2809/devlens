import asyncio
import logging
import smtplib
from email.message import EmailMessage

from app.core import jobs
from app.core.config import settings

logger = logging.getLogger("devlens")


def _send(to: str, subject: str, body: str, html: str | None) -> None:
    message = EmailMessage()
    message["From"] = settings.SMTP_FROM
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)
    if html:
        message.add_alternative(html, subtype="html")
    with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=30) as smtp:
        if settings.SMTP_STARTTLS:
            smtp.starttls()
        if settings.SMTP_USERNAME:
            smtp.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
        smtp.send_message(message)


async def send_email(to: str, subject: str, body: str, html: str | None = None) -> None:
    """Send an email, or log it when SMTP isn't configured (local development).

    Runs in the worker (see queue_email), so failures are logged rather than raised.
    """
    if not settings.SMTP_HOST:
        logger.warning("SMTP_HOST not set; email not sent. To: %s | %s\n%s", to, subject, body)
        return
    try:
        await asyncio.to_thread(_send, to, subject, body, html)
    except (smtplib.SMTPException, OSError) as exc:
        logger.error("Email to %s failed: %s", to, type(exc).__name__)


async def queue_email(to: str, subject: str, body: str, html: str | None = None) -> None:
    """Hand an email to the worker, so a slow or failing mail server never holds up a request."""
    await jobs.enqueue("email", to, subject, body, html)
