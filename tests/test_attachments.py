import base64
import io
from unittest.mock import MagicMock, patch
from urllib.request import Request

import pytest
from pydantic import ValidationError

from email_gateway.mailer import AttachmentError, SMTPMailer, _S3RedirectHandler
from email_gateway.schemas import MAX_BINARY_ATTACHMENT_BYTES, Attachment, EmailRequest, is_s3_url

S3_URL = "https://bucket.s3.us-east-1.amazonaws.com/reports/my%20file.pdf?X-Amz-Signature=secret"


def make_request(*attachments: dict, **extra) -> EmailRequest:
    return EmailRequest(
        recipient_email=["person@example.com"],
        subject="Test",
        body="Hello",
        attachments=list(attachments),
        **extra,
    )


def fake_s3(data: bytes, unread: int = 0) -> MagicMock:
    response = MagicMock(length=unread)
    response.read = io.BytesIO(data).read
    opener = MagicMock()
    opener.return_value.open.return_value.__enter__.return_value = response
    return opener


@pytest.mark.parametrize("body_type", ["html", "plain"])
def test_base64_and_s3_files_are_attached(settings, body_type):
    request = make_request(
        {"filename": "a.txt", "content": base64.encodebytes(b"\x00hi" * 50).decode()},
        {"url": S3_URL},
        {"filename": "mail.eml", "content": "aGk="},
        body_type=body_type,
    )
    with patch("email_gateway.mailer.build_opener", fake_s3(b"%PDF")):
        message = SMTPMailer(settings)._build_message(request)

    assert message.get_content_type() == "multipart/mixed"
    assert [
        (part.get_filename(), part.get_content_type(), part.get_payload(decode=True))
        for part in message.iter_attachments()
    ] == [
        ("a.txt", "text/plain", b"\x00hi" * 50),
        ("my file.pdf", "application/pdf", b"%PDF"),
        ("mail.eml", "application/octet-stream", b"hi"),
    ]
    assert b"Hello" in message.as_bytes()


def test_base64_limit_applies_to_the_total():
    half = base64.b64encode(b"x" * (MAX_BINARY_ATTACHMENT_BYTES // 2)).decode()
    files = [{"filename": "a", "content": half}, {"filename": "b", "content": half}]
    make_request(*files)
    with pytest.raises(ValidationError, match="10 MB"):
        make_request(*files, {"filename": "c", "content": "eA=="})


@pytest.mark.parametrize(
    "attachment",
    [
        {"filename": "a.txt"},
        {"filename": "a.txt", "content": "aGk=", "url": S3_URL},
        {"filename": "a.txt", "content": "not base64!"},
        {"filename": "a.txt", "content": ""},
        {"content": "aGk="},
        {"filename": "a\r\nBcc: x@example.com", "content": "aGk="},
        {"filename": "../a.txt", "content": "aGk="},
        {"url": "https://bucket.s3.amazonaws.com/"},
        {"url": "https://bucket.s3.amazonaws.com/a%0Ab"},
    ],
)
def test_invalid_attachments_are_rejected(attachment):
    with pytest.raises(ValidationError):
        Attachment(**attachment)


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        (S3_URL, True),
        ("https://my.bucket.s3.amazonaws.com/a", True),
        ("https://s3.eu-west-1.amazonaws.com/bucket/a", True),
        ("https://bucket.s3-us-west-2.amazonaws.com/a", True),
        ("https://bucket.s3.dualstack.us-gov-west-1.amazonaws.com/a", True),
        ("https://bucket.s3-accelerate.amazonaws.com/a", True),
        ("http://bucket.s3.amazonaws.com/a", False),
        ("https://169.254.169.254/latest/meta-data", False),
        ("https://bucket.s3.amazonaws.com.evil.com/a", False),
        ("https://evil.com/bucket.s3.amazonaws.com", False),
        ("https://bucket.s3.amazonaws.com@evil.com/a", False),
        ("https://s3-x-1.us-east-1.elb.amazonaws.com/a", False),
        ("https://ec2-1-2-3-4.compute-1.amazonaws.com/a", False),
        ("file:///etc/passwd", False),
    ],
)
def test_only_s3_urls_are_allowed(url, allowed):
    assert is_s3_url(url) is allowed


def test_redirects_cannot_leave_s3():
    with pytest.raises(OSError, match="outside S3"):
        _S3RedirectHandler().redirect_request(
            Request(S3_URL), io.BytesIO(), 307, "", {}, "https://169.254.169.254/"
        )


def test_s3_failures_do_not_send_or_leak_the_url(settings):
    mailer = SMTPMailer(settings)
    request = make_request({"url": S3_URL})
    failing = MagicMock()
    failing.return_value.open.side_effect = OSError(S3_URL)

    with patch("email_gateway.mailer.smtplib.SMTP") as smtp:
        with (
            patch("email_gateway.mailer.build_opener", failing),
            pytest.raises(AttachmentError) as error,
        ):
            mailer.send(request)
        assert "secret" not in str(error.value)
        with (
            patch("email_gateway.mailer.build_opener", fake_s3(b"partial", unread=5)),
            pytest.raises(AttachmentError, match="Could not download"),
        ):
            mailer.send(request)
        with (
            patch("email_gateway.mailer.MAX_S3_ATTACHMENT_BYTES", 3),
            patch("email_gateway.mailer.build_opener", fake_s3(b"four")),
            pytest.raises(AttachmentError, match="25 MB"),
        ):
            mailer.send(request)
    smtp.assert_not_called()
