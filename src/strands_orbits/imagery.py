"""Third-party imagery tasking: the contract a vendor plug-in follows, and the desk that keeps it safe.

AWS Ground Station books antenna time. It cannot order pictures from someone else's satellite (see
docs/SATELLITE_VENDORS.md). To task a commercial imager you call that vendor's own API. This module holds the
shape of that call so every vendor behaves the same way and none can spend money without a person saying yes.

A vendor plug-in implements ``ImageryProvider``. The ``ImageryDesk`` wraps it:

- Orders are OFF until ``ORBITS_IMAGERY_MAX_USD`` is set above zero. Free to install, free to run.
- A quote comes first. An order above the cap, or above the area cap, is refused.
- A person types a one-time code on the terminal before any order. The model cannot answer it.
- The same request never orders twice (an idempotency key plus a local record).
- Every step is written to the ledger.

No vendor code ships here: it would need paid keys to test. See docs/third-party-tasking.md.
"""

from __future__ import annotations

import hashlib
import importlib
import math
import os
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

from .errors import ConfigError, OrbitsError
from .ledger import Ledger
from .purchasing import LocalSwitch, PurchasingError, require_on, warning

EARTH_KM_PER_DEGREE = 111.32
DEFAULT_MAX_KM2 = 2500.0
APPROVAL_SECONDS = 300


class ImageryError(OrbitsError):
    """An imagery request was refused or a vendor failed."""


@dataclass(frozen=True)
class ImageryRequest:
    """What to photograph. Times are UTC like 2026-12-20T07:37:00Z."""

    west: float
    south: float
    east: float
    north: float
    start: str
    end: str
    sensor: str = "optical"  # optical | sar | thermal | multispectral
    resolution_m: float | None = None
    max_cloud_percent: int | None = None

    def __post_init__(self) -> None:
        values = (self.west, self.south, self.east, self.north)
        if not all(isinstance(v, int | float) and math.isfinite(v) for v in values):
            raise ImageryError("the area must be four finite numbers")
        if not (-180 <= self.west < self.east <= 180 and -90 <= self.south < self.north <= 90):
            raise ImageryError("the area must be west < east and south < north, in degrees")
        if self.sensor not in {"optical", "sar", "thermal", "multispectral"}:
            raise ImageryError("sensor must be optical, sar, thermal or multispectral")
        if self.resolution_m is not None and not (
            math.isfinite(self.resolution_m) and 0.1 <= self.resolution_m <= 1000
        ):
            raise ImageryError("resolution_m must be between 0.1 and 1000")
        if self.max_cloud_percent is not None and not 0 <= self.max_cloud_percent <= 100:
            raise ImageryError("max_cloud_percent must be between 0 and 100")
        if not (self.start < self.end and self.start.endswith("Z") and self.end.endswith("Z")):
            raise ImageryError("start and end must be UTC times like 2026-12-20T07:37:00Z, start before end")

    @property
    def area_km2(self) -> float:
        middle = math.radians((self.south + self.north) / 2)
        width = (self.east - self.west) * EARTH_KM_PER_DEGREE * math.cos(middle)
        height = (self.north - self.south) * EARTH_KM_PER_DEGREE
        return abs(width * height)

    def key(self, provider: str) -> str:
        """Same request, same key. A vendor that supports idempotency keys uses it to refuse a double order."""
        raw = "|".join(str(v) for v in (provider, *asdict(self).values()))
        return hashlib.sha256(raw.encode()).hexdigest()[:32]


@dataclass(frozen=True)
class Quote:
    provider: str
    price: float
    currency: str = "USD"
    expires: str = ""
    quote_id: str = ""
    details: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Order:
    provider: str
    order_id: str
    status: str  # a short word from the vendor: queued, tasked, collected, delivered, failed, cancelled
    delivery: Mapping[str, Any] = field(default_factory=dict)  # for example {"s3_uri": "s3://bucket/key"}


class ImageryProvider(Protocol):
    """What a vendor plug-in must offer. Keep each method small and let errors raise ``ImageryError``."""

    name: str

    def quote(self, request: ImageryRequest) -> Quote: ...

    def order(self, request: ImageryRequest, quote: Quote, idempotency_key: str) -> Order: ...

    def status(self, order_id: str) -> Order: ...

    def cancel(self, order_id: str) -> Order: ...


def load_providers(spec: str | None = None) -> dict[str, ImageryProvider]:
    """Load plug-ins named in ``ORBITS_IMAGERY_PROVIDERS`` as ``package.module:factory`` separated by commas.

    The factory takes no arguments and reads its own keys from the environment. This is trusted code, like a
    launch director file: only name modules you have read.
    """
    spec = os.environ.get("ORBITS_IMAGERY_PROVIDERS", "") if spec is None else spec
    found: dict[str, ImageryProvider] = {}
    for item in (part.strip() for part in spec.split(",") if part.strip()):
        module_name, _, factory_name = item.partition(":")
        if not module_name or not factory_name:
            raise ConfigError(f"imagery provider {item!r} must look like package.module:factory")
        provider = getattr(importlib.import_module(module_name), factory_name)()
        if not getattr(provider, "name", ""):
            raise ConfigError(f"imagery provider {item!r} has no name")
        found[str(provider.name)] = provider
    return found


def _vendor(order: Order) -> dict[str, Any]:
    """An order as a dict. The vendor's own word for it is ``vendor_status``; ``status`` is ours."""
    data = asdict(order)
    data["vendor_status"] = data.pop("status")
    return data


class ImageryDesk:
    def __init__(
        self,
        providers: Mapping[str, ImageryProvider],
        approver: Any,
        *,
        max_usd: float | None = None,
        max_km2: float | None = None,
        ledger: Ledger | None = None,
        purchasing: Any = None,
    ) -> None:
        self.providers = dict(providers)
        self.purchasing = purchasing or LocalSwitch()
        self.approver = approver
        self.max_usd = float(os.environ.get("ORBITS_IMAGERY_MAX_USD", "0") or 0) if max_usd is None else max_usd
        self.max_km2 = float(os.environ.get("ORBITS_IMAGERY_MAX_KM2", DEFAULT_MAX_KM2)) if max_km2 is None else max_km2
        self.ledger = ledger or Ledger()

    def _provider(self, name: str) -> ImageryProvider:
        try:
            return self.providers[name]
        except KeyError:
            known = ", ".join(sorted(self.providers)) or "none are set up"
            raise ImageryError(f"unknown imagery provider {name!r}; available: {known}") from None

    def _check_area(self, request: ImageryRequest) -> None:
        if request.area_km2 > self.max_km2:
            raise ImageryError(f"the area is {request.area_km2:.0f} km2; the limit is {self.max_km2:.0f} km2")

    def names(self) -> list[str]:
        return sorted(self.providers)

    def quote(self, provider: str, request: ImageryRequest) -> dict[str, Any]:
        self._check_area(request)
        quote = self._provider(provider).quote(request)
        self.ledger.append("imagery_quote", provider=provider, price=quote.price, currency=quote.currency)
        return {"status": "quoted", "area_km2": round(request.area_km2, 1), **asdict(quote)}

    def order(self, provider: str, request: ImageryRequest) -> dict[str, Any]:
        if self.max_usd <= 0:
            raise ImageryError(
                "imagery orders are off. Set ORBITS_IMAGERY_MAX_USD to the most you will pay for one order"
            )
        try:
            require_on(self.purchasing.status(), "an imagery order")
        except PurchasingError as exc:
            raise ImageryError(str(exc)) from exc
        self._check_area(request)
        vendor = self._provider(provider)
        key = request.key(provider)
        if any(e.get("key") == key and e.get("event") == "imagery_order" for e in self.ledger.read(limit=1000)):
            raise ImageryError("this exact request was already ordered; check its status instead")
        quote = vendor.quote(request)
        if not math.isfinite(quote.price) or quote.price <= 0 or quote.price > self.max_usd:
            raise ImageryError(f"the quote is {quote.price} {quote.currency}; the limit is {self.max_usd:g} USD")
        summary = (
            f"Order satellite imagery from {provider}.\n"
            f"Area {request.west:g},{request.south:g},{request.east:g},{request.north:g} "
            f"({request.area_km2:.0f} km2), {request.sensor}, {request.start} to {request.end}.\n"
            f"{warning(f'An order from {provider}', quote.price, quote.currency)}"
        )
        code = hashlib.sha256((key + str(quote.price)).encode()).hexdigest()[:6]
        approved_by = self.approver.approve(summary, code, APPROVAL_SECONDS)
        if approved_by is None:
            self.ledger.append("imagery_order_denied", provider=provider, key=key)
            return {"status": "denied", "reason": "no human approval"}
        order = vendor.order(request, quote, key)
        self.ledger.append(
            "imagery_order",
            provider=provider,
            key=key,
            order_id=order.order_id,
            price=quote.price,
            approved_by=approved_by,
        )
        return {**_vendor(order), "status": "ordered", "approved_by": approved_by}

    def status(self, provider: str, order_id: str) -> dict[str, Any]:
        return {**_vendor(self._provider(provider).status(order_id)), "status": "ok"}

    def cancel(self, provider: str, order_id: str) -> dict[str, Any]:
        order = self._provider(provider).cancel(order_id)
        self.ledger.append("imagery_cancel", provider=provider, order_id=order_id)
        return {**_vendor(order), "status": "ok"}


ProviderFactory = Callable[[], ImageryProvider]
