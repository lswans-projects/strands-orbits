"""Identity checks for every data-tool call.

Tokens are verified for this demo with HMAC. A deployment should replace the
signer with its vetted IdP's verifier. The tool identity always comes from the
verified token, never from a user-supplied name.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .config import OrbitsConfig
from .output_filter import AggregateResult, FilteredRows, ToolOutputFilter
from .store import StoredFeed, ValidatedFeedStore


class IdentityError(Exception):
    """Base class for identity refusals."""


class AccessDenied(IdentityError):
    """The caller is not allowed to perform this action."""


class TokenInvalid(AccessDenied):
    """A token is malformed or its signature does not verify."""


class TokenExpired(AccessDenied):
    """A token is outside its valid time window."""


class ClaimRevoked(AccessDenied):
    """A subject or token has been revoked."""


class USPersonClaimRequired(AccessDenied):
    """The token does not carry a verified US-person claim."""


@dataclass(frozen=True)
class IdentityClaims:
    subject: str
    us_person: bool
    issued_at: datetime
    expires_at: datetime
    token_id: str
    issuer: str


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("time must be timezone-aware")
    return value.astimezone(UTC)


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


class TokenSigner:
    """Issue and verify demo tokens. Replace with an IdP verifier for real use."""

    def __init__(self, secret: bytes, *, issuer: str = "strands-orbits-demo") -> None:
        if not isinstance(secret, bytes) or len(secret) < 16:
            raise ValueError("token secret must be at least 16 bytes")
        self._secret = secret
        self.issuer = issuer

    def _signature(self, payload: str) -> str:
        digest = hmac.new(self._secret, payload.encode("ascii"), hashlib.sha256).digest()
        return _b64encode(digest)

    def issue(
        self,
        subject: str,
        *,
        us_person: bool,
        now: datetime,
        ttl_seconds: float,
        token_id: str | None = None,
    ) -> str:
        instant = _as_utc(now)
        if not isinstance(subject, str) or not subject or len(subject) > 128:
            raise ValueError("subject must be 1-128 characters")
        if not isinstance(us_person, bool):
            raise ValueError("us_person must be a boolean")
        if isinstance(ttl_seconds, bool) or not math.isfinite(ttl_seconds) or ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be finite and greater than zero")
        issued_timestamp = int(instant.timestamp())
        expires_timestamp = int(instant.timestamp() + ttl_seconds)
        try:
            datetime.fromtimestamp(expires_timestamp, UTC)
        except (OverflowError, OSError, ValueError) as exc:
            raise ValueError("ttl_seconds is outside the supported range") from exc
        claims = {
            "sub": subject,
            "us_person": us_person,
            "iat": issued_timestamp,
            "exp": expires_timestamp,
            "jti": token_id or uuid.uuid4().hex,
            "iss": self.issuer,
        }
        payload = _b64encode(json.dumps(claims, separators=(",", ":"), sort_keys=True).encode("utf-8"))
        return f"{payload}.{self._signature(payload)}"

    def verify(self, token: str, now: datetime | None = None) -> IdentityClaims:
        instant = _as_utc(now or datetime.now(UTC))
        if not isinstance(token, str) or token.count(".") != 1:
            raise TokenInvalid("token is malformed")
        payload, signature = token.split(".", 1)
        try:
            expected_signature = self._signature(payload)
        except (UnicodeEncodeError, ValueError):
            raise TokenInvalid("token is malformed") from None
        if not signature.isascii() or not hmac.compare_digest(signature, expected_signature):
            raise TokenInvalid("token signature is invalid")
        try:
            raw = json.loads(_b64decode(payload))
        except (ValueError, UnicodeDecodeError) as exc:
            raise TokenInvalid("token payload is invalid") from exc
        if not isinstance(raw, dict) or raw.get("iss") != self.issuer:
            raise TokenInvalid("token issuer is invalid")
        subject = raw.get("sub")
        token_id = raw.get("jti")
        issued_at = raw.get("iat")
        expires_at = raw.get("exp")
        if not isinstance(subject, str) or not subject or len(subject) > 128:
            raise TokenInvalid("token subject is invalid")
        if not isinstance(token_id, str) or not token_id or len(token_id) > 128:
            raise TokenInvalid("token id is invalid")
        if isinstance(issued_at, bool) or not isinstance(issued_at, int):
            raise TokenInvalid("token issue time is invalid")
        if isinstance(expires_at, bool) or not isinstance(expires_at, int):
            raise TokenInvalid("token expiry is invalid")
        if expires_at <= issued_at:
            raise TokenInvalid("token expiry must follow issue time")
        if instant.timestamp() >= expires_at:
            raise TokenExpired("token has expired")
        if issued_at > instant.timestamp() + 60:
            raise TokenInvalid("token issue time is in the future")
        try:
            issued_datetime = datetime.fromtimestamp(issued_at, UTC)
            expires_datetime = datetime.fromtimestamp(expires_at, UTC)
        except (OverflowError, OSError, ValueError):
            raise TokenInvalid("token timestamps are outside the supported range") from None
        return IdentityClaims(
            subject=subject,
            us_person=raw.get("us_person") is True,
            issued_at=issued_datetime,
            expires_at=expires_datetime,
            token_id=token_id,
            issuer=self.issuer,
        )


class RevocationStore:
    """Local revocation list. Check it on every call."""

    def __init__(self) -> None:
        self._subjects: dict[str, datetime] = {}
        self._tokens: dict[str, datetime] = {}

    def revoke_subject(self, subject: str, *, at: datetime | None = None) -> None:
        self._subjects[subject] = _as_utc(at or datetime.now(UTC))

    def revoke_token(self, token_id: str, *, at: datetime | None = None) -> None:
        self._tokens[token_id] = _as_utc(at or datetime.now(UTC))

    def is_revoked(self, claims: IdentityClaims) -> bool:
        return claims.subject in self._subjects or claims.token_id in self._tokens


class IdentityService:
    """Verify identity and the US-person claim on every data-tool call."""

    def __init__(
        self,
        signer: TokenSigner,
        *,
        revocations: RevocationStore | None = None,
        config: OrbitsConfig | None = None,
        revocation_check_seconds: float | None = None,
    ) -> None:
        settings = config or OrbitsConfig.from_env()
        self.signer = signer
        self.revocations = revocations or RevocationStore()
        self.revocation_check_seconds = (
            settings.revocation_max_seconds if revocation_check_seconds is None else revocation_check_seconds
        )
        if not math.isfinite(self.revocation_check_seconds) or self.revocation_check_seconds <= 0:
            raise ValueError("revocation_check_seconds must be finite and greater than zero")
        self._verification_cache: dict[str, tuple[IdentityClaims, datetime]] = {}

    def authorize(self, token: str, now: datetime | None = None) -> IdentityClaims:
        instant = _as_utc(now or datetime.now(UTC))
        if not isinstance(token, str):
            raise TokenInvalid("token is malformed")
        try:
            digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        except UnicodeEncodeError:
            raise TokenInvalid("token is malformed") from None
        cached = self._verification_cache.get(digest)
        if cached is not None:
            claims, verified_at = cached
            age = (instant - verified_at).total_seconds()
            if age <= self.revocation_check_seconds and instant < claims.expires_at:
                pass
            else:
                claims = self.signer.verify(token, instant)
                self._verification_cache[digest] = (claims, instant)
        else:
            claims = self.signer.verify(token, instant)
            self._verification_cache[digest] = (claims, instant)
        if instant >= claims.expires_at:
            raise TokenExpired("token has expired")
        if not claims.us_person:
            raise USPersonClaimRequired("US-person claim required")
        if self.revocations.is_revoked(claims):
            raise ClaimRevoked("identity claim has been revoked")
        return claims


class IdentityBoundTool:
    """Call a handler with the token's subject, never a caller-supplied user."""

    def __init__(self, identity: IdentityService, handler: Callable[..., object]) -> None:
        self.identity = identity
        self.handler = handler

    def call(
        self,
        token: str,
        *,
        act_as: str | None = None,
        now: datetime | None = None,
        **kwargs: object,
    ) -> object:
        claims = self.identity.authorize(token, now)
        if act_as is not None and act_as != claims.subject:
            raise AccessDenied("cannot act as another user")
        kwargs["user_id"] = claims.subject
        return self.handler(**kwargs)


class SecureDataTool:
    """Data-tool facade that authorizes before every operation."""

    def __init__(
        self,
        identity: IdentityService,
        *,
        output_filter: ToolOutputFilter | None = None,
        feed_store: ValidatedFeedStore | None = None,
    ) -> None:
        self.identity = identity
        self.output_filter = output_filter
        self.feed_store = feed_store

    def _authorize(self, token: str, act_as: str | None, now: datetime | None) -> IdentityClaims:
        claims = self.identity.authorize(token, now)
        if act_as is not None and act_as != claims.subject:
            raise AccessDenied("cannot act as another user")
        return claims

    def filter_aggregates(
        self,
        token: str,
        table: str,
        category: str,
        values: Sequence[object],
        *,
        group_size: int,
        act_as: str | None = None,
        now: datetime | None = None,
    ) -> AggregateResult:
        self._authorize(token, act_as, now)
        if self.output_filter is None:
            raise RuntimeError("no output filter configured")
        return self.output_filter.filter_aggregates(table, category, values, group_size=group_size)

    def filter_rows(
        self,
        token: str,
        table: str,
        category: str,
        rows: Iterable[Mapping[str, object]],
        *,
        group_size: int,
        requested_columns: Sequence[str] = (),
        act_as: str | None = None,
        now: datetime | None = None,
    ) -> FilteredRows:
        self._authorize(token, act_as, now)
        if self.output_filter is None:
            raise RuntimeError("no output filter configured")
        return self.output_filter.filter_rows(
            table,
            category,
            rows,
            group_size=group_size,
            requested_columns=requested_columns,
        )

    def read_feed(
        self,
        token: str,
        path: Path,
        *,
        act_as: str | None = None,
        now: datetime | None = None,
    ) -> StoredFeed:
        self._authorize(token, act_as, now)
        if self.feed_store is None:
            raise RuntimeError("no feed store configured")
        return self.feed_store.read(path)

    def call(
        self,
        token: str,
        handler: Callable[..., object],
        *,
        act_as: str | None = None,
        now: datetime | None = None,
        **kwargs: object,
    ) -> object:
        return IdentityBoundTool(self.identity, handler).call(
            token,
            act_as=act_as,
            now=now,
            **kwargs,
        )
