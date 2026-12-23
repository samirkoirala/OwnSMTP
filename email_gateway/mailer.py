"""SMTP message construction and delivery."""

import logging
import mimetypes
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from http.client import HTTPException, HTTPMessage
from typing import IO
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .config import Settings
from .schemas import EmailRequest, is_s3_url

logger = logging.getLogger(__name__)

# Most SMTP providers reject messages above about 25 MB.
MAX_S3_ATTACHMENT_BYTES = 25 * 1024 * 1024


class MailDeliveryError(Exception):
    """Raised when an SMTP server does not accept a complete message."""


class SenderNotAllowedError(Exception):
    """Raised when a request uses a sender outside the configured domains."""


class AttachmentError(Exception):
    """Raised when an S3 attachment cannot be downloaded."""


class _S3RedirectHandler(HTTPRedirectHandler):
    """Follow S3's regional redirects, but never leave S3."""

    def redirect_request(
        self, req: Request, fp: IO[bytes], code: int, msg: str, headers: HTTPMessage, newurl: str
    ) -> Request | None:
        if not is_s3_url(newurl):
            raise OSError("Redirect outside S3")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download_s3(url: str, filename: str, limit: int, timeout: float) -> bytes:
    try:
        with build_opener(_S3RedirectHandler).open(url, timeout=timeout) as response:
            data: bytes = response.read(limit + 1)
            unread = response.length
    except (OSError, HTTPException, ValueError):
        # The URL may be presigned, so keep it out of the error.
        raise AttachmentError(f"Could not download attachment: {filename}") from None
    if len(data) > limit:
        raise AttachmentError("S3 attachments must not exceed 25 MB in total")
    if unread:  # read(n) returns short data silently if the connection drops
        raise AttachmentError(f"Could not download attachment: {filename}")
    return data


class SMTPMailer:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def send(self, request: EmailRequest) -> None:
        if request.from_email and not self.settings.allows_sender(request.from_email):
            raise SenderNotAllowedError("Sender domain is not allowed")
        message = self._build_message(request)
        recipients = [str(address) for address in request.recipient_email]

        try:
            with self._connect() as server:
                server.ehlo()
                if self.settings.smtp_security == "starttls":
                    if not server.has_extn("starttls"):
                        raise MailDeliveryError("SMTP server does not support STARTTLS")
                    server.starttls(context=ssl.create_default_context())
                    server.ehlo()
                if self.settings.smtp_auth:
                    server.login(self.settings.smtp_username, self.settings.smtp_password)
                refused = server.send_message(
                    message,
                    from_addr=str(self.settings.smtp_from_email),
                    to_addrs=recipients,
                )
        except MailDeliveryError:
            raise
        except (smtplib.SMTPException, OSError) as exc:
            raise MailDeliveryError("SMTP delivery failed") from exc

        if refused:
            logger.warning("SMTP server refused %d recipient(s)", len(refused))
            raise MailDeliveryError("SMTP server refused one or more recipients")

        logger.info("Email accepted by SMTP server for %d recipient(s)", len(recipients))

    def _connect(self) -> smtplib.SMTP:
        if self.settings.smtp_security == "ssl":
            return smtplib.SMTP_SSL(
                host=self.settings.smtp_host,
                port=self.settings.smtp_port,
                timeout=self.settings.smtp_timeout_seconds,
                context=ssl.create_default_context(),
            )
        return smtplib.SMTP(
            host=self.settings.smtp_host,
            port=self.settings.smtp_port,
            timeout=self.settings.smtp_timeout_seconds,
        )

    def _build_message(self, request: EmailRequest) -> EmailMessage:
        visible_email = request.from_email or self.settings.smtp_from_email
        visible_name = request.from_name or self.settings.smtp_from_name
        message = EmailMessage()
        message["From"] = formataddr((visible_name, str(visible_email)))
        message["To"] = ", ".join(str(address) for address in request.recipient_email)
        message["Subject"] = request.subject
        domain = str(self.settings.smtp_from_email).split("@", 1)[1]
        message["Message-ID"] = make_msgid(domain=domain)
        if request.reply_to:
            message["Reply-To"] = str(request.reply_to)

        if request.body_type == "html":
            message.set_content("This message contains HTML. View it in an HTML-capable client.")
            message.add_alternative(request.body, subtype="html")
        else:
            message.set_content(request.body)
        self._add_attachments(message, request)
        return message

    def _add_attachments(self, message: EmailMessage, request: EmailRequest) -> None:
        s3_budget = MAX_S3_ATTACHMENT_BYTES
        for attachment in request.attachments:
            filename = attachment.filename or "attachment"
            data = attachment.content
            if data is None:
                data = _download_s3(
                    str(attachment.url), filename, s3_budget, self.settings.smtp_timeout_seconds
                )
                s3_budget -= len(data)
            mime_type, encoding = mimetypes.guess_type(filename)
            # message/* and multipart/* must not be base64-encoded (RFC 2045).
            if not mime_type or encoding or mime_type.startswith(("message/", "multipart/")):
                mime_type = "application/octet-stream"
            maintype, subtype = mime_type.split("/", 1)
            message.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
