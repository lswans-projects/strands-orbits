"""IMDSv2-only instance metadata access.

No method in this module can issue an IMDSv1 request. A metadata read needs a
token obtained with a PUT, and a missing token fails before transport.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import unquote

_METADATA_HOST = "169.254.169.254"


class IMDSv2Required(Exception):
    """A metadata call did not use IMDSv2."""


@dataclass(frozen=True)
class IMDSv2Request:
    method: str
    url: str
    headers: Mapping[str, str]


class IMDSv2Transport(Protocol):
    def __call__(self, request: IMDSv2Request) -> object:
        """Perform one metadata request."""


class IMDSv2Client:
    def __init__(self, transport: IMDSv2Transport | None = None) -> None:
        self.transport = transport

    def get_token(self, *, ttl_seconds: int = 60) -> str:
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or not 1 <= ttl_seconds <= 21600:
            raise ValueError("IMDSv2 token TTL must be between 1 and 21600 seconds")
        request = IMDSv2Request(
            method="PUT",
            url=f"http://{_METADATA_HOST}/latest/api/token",
            headers={"X-aws-ec2-metadata-token-ttl-seconds": str(ttl_seconds)},
        )
        response = self._send(request)
        token = getattr(response, "body", b"")
        if isinstance(token, bytes):
            try:
                token = token.decode("utf-8")
            except UnicodeDecodeError:
                raise IMDSv2Required("IMDSv2 token response was not valid UTF-8") from None
        if not isinstance(token, str) or not token:
            raise IMDSv2Required("IMDSv2 token response was empty")
        if any(ord(char) < 32 or ord(char) == 127 for char in token):
            raise IMDSv2Required("IMDSv2 token contains control characters")
        return token

    def get(self, path: str, *, token: str | None = None) -> object:
        if token is None or not token.strip():
            raise IMDSv2Required("IMDSv2 token is required; IMDSv1-style calls are refused")
        if any(ord(char) < 32 or ord(char) == 127 for char in token):
            raise IMDSv2Required("IMDSv2 token contains control characters")
        decoded = unquote(path)
        if (
            not decoded.startswith("/latest/meta-data/")
            or ".." in decoded
            or "\\" in decoded
            or any(ord(char) < 32 or ord(char) == 127 for char in decoded)
        ):
            raise ValueError("metadata path is not allowed")
        request = IMDSv2Request(
            method="GET",
            url=f"http://{_METADATA_HOST}{path}",
            headers={"X-aws-ec2-metadata-token": token},
        )
        return self._send(request)

    def _send(self, request: IMDSv2Request) -> object:
        if self.transport is None:
            raise IMDSv2Required("no IMDSv2 transport is configured")
        return self.transport(request)


METADATA_OPTIONS = {
    "HttpTokens": "required",
    "HttpPutResponseHopLimit": 1,
    "HttpEndpoint": "enabled",
}
