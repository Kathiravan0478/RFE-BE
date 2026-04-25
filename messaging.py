"""
Open-source messaging: Redis-backed event queue + SMTP email (Nodemailer-style transport).

Replaces AWS SQS + SES. Compatible with any SMTP provider (Mailpit, Mailhog, Postfix,
SendGrid/Mailgun SMTP relay, Gmail app passwords, etc.).
"""

from __future__ import annotations

import json
import logging
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any, Dict, Optional

import redis.asyncio as aioredis
from aiosmtplib import SMTP

from config import settings

logger = logging.getLogger(__name__)

EVENT_QUEUE_KEY = "rfq:notification_events"


class RedisEventQueue:
    """LPUSH / BRPOP event bus (open alternative to SQS)."""

    def __init__(self, redis_url: str):
        self._redis_url = redis_url
        self._client: Optional[aioredis.Redis] = None

    async def _client_conn(self) -> aioredis.Redis:
        if self._client is None:
            self._client = aioredis.from_url(
                self._redis_url,
                decode_responses=True,
            )
        return self._client

    async def publish_event(
        self, event: Dict[str, Any], message_group_id: Optional[str] = None
    ) -> Optional[str]:
        """
        Push a JSON event onto the queue.

        message_group_id is accepted for API compatibility with the former SQS FIFO
        publisher; ordering is best-effort per Redis list semantics.
        """
        del message_group_id  # unused
        try:
            r = await self._client_conn()
            body = json.dumps(event)
            await r.lpush(EVENT_QUEUE_KEY, body)
            logger.info("Published event to Redis queue: %s", event.get("event"))
            return body
        except Exception as e:
            logger.error("Failed to publish event to Redis: %s", e)
            raise

    async def brpop_event(self, timeout: int = 5) -> Optional[Dict[str, Any]]:
        """Blocking pop of one event (right end = FIFO with LPUSH)."""
        r = await self._client_conn()
        result = await r.brpop(EVENT_QUEUE_KEY, timeout=timeout)
        if not result:
            return None
        _, raw = result
        return json.loads(raw)

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


class SMTPEmailService:
    """Async SMTP sender — same role as Nodemailer transports (smtp, sendmail, etc.)."""

    def __init__(self) -> None:
        self._host = settings.SMTP_HOST
        self._port = settings.SMTP_PORT
        self._user = settings.SMTP_USER
        self._password = settings.SMTP_PASSWORD
        self._from = settings.SMTP_FROM_EMAIL
        self._starttls = settings.SMTP_STARTTLS
        self._use_ssl = settings.SMTP_USE_SSL

    def configured(self) -> bool:
        return bool(self._host and self._from)

    async def send_email(
        self,
        recipient: str,
        subject: str,
        html_body: str,
        text_body: Optional[str] = None,
    ) -> Optional[str]:
        if not self.configured():
            logger.warning("SMTP not configured (SMTP_HOST / SMTP_FROM_EMAIL) — skip send")
            return None

        plain = text_body if text_body is not None else ""

        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = self._from
        msg["To"] = recipient
        msg.attach(MIMEText(plain, "plain", "utf-8"))
        msg.attach(MIMEText(html_body, "html", "utf-8"))

        smtp = SMTP(
            hostname=self._host,
            port=self._port,
            use_tls=self._use_ssl,
        )
        try:
            await smtp.connect()
            if self._starttls and not self._use_ssl:
                await smtp.starttls()
            if self._user and self._password:
                await smtp.login(self._user, self._password)
            await smtp.send_message(msg)
            logger.info("Email sent to %s", recipient)
            return recipient
        except Exception as e:
            logger.error("Failed to send email to %s: %s", recipient, e)
            raise
        finally:
            try:
                await smtp.quit()
            except Exception:
                pass

    async def send_bulk_email(
        self,
        recipients: list,
        subject: str,
        html_body: str,
        text_body: Optional[str] = None,
    ) -> list:
        sent: list = []
        for recipient in recipients:
            try:
                await self.send_email(recipient, subject, html_body, text_body)
                sent.append(recipient)
            except Exception as e:
                logger.error("Failed to send email to %s: %s", recipient, e)
        return sent


def _build_event_queue() -> Optional[RedisEventQueue]:
    if not settings.EVENT_QUEUE_ENABLED or not settings.REDIS_URL:
        return None
    return RedisEventQueue(settings.REDIS_URL)


event_queue = _build_event_queue()
smtp_email_service = SMTPEmailService()
