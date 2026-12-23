"""HTTP request and response models."""

import base64
import re
from typing import Annotated, Literal
from urllib.parse import unquote, urlsplit

from pydantic import (
    BaseModel,
    BeforeValidator,
    EmailStr,
    Field,
    WithJsonSchema,
    field_validator,
    model_validator,
)

MAX_BINARY_ATTACHMENT_BYTES = 10 * 1024 * 1024

# Strict on purpose: the relay downloads these URLs, so any looser match allows SSRF.
_REGION = r"[a-z]{2}(?:-[a-z]+)+-\d"
_S3_HOST = re.compile(
    rf"(?:[a-z0-9._-]+\.)?s3(?:-accelerate|-accesspoint|-{_REGION})?"
    rf"(?:\.dualstack)?(?:\.{_REGION})?\.amazonaws\.com(?:\.cn)?",
    re.IGNORECASE,
)


def is_s3_url(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and _S3_HOST.fullmatch(parts.netloc) is not None


def _decode_base64(value: object) -> bytes:
    if not isinstance(value, str):
        raise ValueError("content must be a base64 string")
    try:
        return base64.b64decode("".join(value.split()), validate=True)
    except ValueError:
        raise ValueError("content must be valid base64") from None


class Attachment(BaseModel):
    """A file given either as base64 content or as an S3 HTTPS URL."""

    filename: str | None = Field(
        default=None,
        max_length=255,
        description="Required with content; defaults to the object name with url.",
    )
    content: (
        Annotated[
            bytes,
            BeforeValidator(_decode_base64),
            WithJsonSchema({"type": "string", "format": "byte"}),
        ]
        | None
    ) = Field(default=None, min_length=1, description="Base64-encoded file, 10 MB total.")
    url: str | None = Field(
        default=None,
        max_length=8192,
        description="Public or presigned S3 HTTPS URL.",
    )

    @field_validator("url")
    @classmethod
    def require_s3_url(cls, value: str | None) -> str | None:
        if value is not None and not is_s3_url(value):
            raise ValueError("url must be an https:// Amazon S3 URL")
        return value

    @model_validator(mode="after")
    def validate_source_and_filename(self) -> "Attachment":
        if (self.content is None) == (self.url is None):
            raise ValueError("provide exactly one of content or url")
        if not self.filename and self.url:
            self.filename = unquote(urlsplit(self.url).path).rsplit("/", 1)[-1]
        if not self.filename:
            raise ValueError("filename is required")
        if not self.filename.isprintable() or "/" in self.filename or "\\" in self.filename:
            raise ValueError("filename must not contain control characters or slashes")
        return self


class EmailRequest(BaseModel):
    recipient_email: list[EmailStr] = Field(min_length=1, max_length=50)
    subject: str = Field(min_length=1, max_length=255)
    body: str = Field(min_length=1, max_length=1_000_000)
    body_type: Literal["html", "plain"] = "html"
    from_email: EmailStr | None = None
    from_name: str | None = Field(default=None, min_length=1, max_length=255)
    reply_to: EmailStr | None = None
    attachments: list[Attachment] = Field(default_factory=list, max_length=20)

    @field_validator("attachments")
    @classmethod
    def limit_binary_size(cls, value: list[Attachment]) -> list[Attachment]:
        if sum(len(item.content or b"") for item in value) > MAX_BINARY_ATTACHMENT_BYTES:
            raise ValueError("base64 attachments must not exceed 10 MB in total")
        return value

    @field_validator("subject")
    @classmethod
    def reject_header_newlines(cls, value: str) -> str:
        if "\r" in value or "\n" in value:
            raise ValueError("subject must not contain newlines")
        return value

    @field_validator("from_name")
    @classmethod
    def reject_sender_name_header_newlines(cls, value: str | None) -> str | None:
        if value is not None and ("\r" in value or "\n" in value):
            raise ValueError("from_name must not contain newlines")
        return value

    @field_validator("recipient_email")
    @classmethod
    def reject_duplicate_recipients(cls, value: list[EmailStr]) -> list[EmailStr]:
        normalized = [str(address).lower() for address in value]
        if len(normalized) != len(set(normalized)):
            raise ValueError("recipient_email must not contain duplicates")
        return value


class EmailResponse(BaseModel):
    status: Literal["success"] = "success"
    message: str = "Email accepted by SMTP server"


class HealthResponse(BaseModel):
    status: Literal["ok", "ready"]
