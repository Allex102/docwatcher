"""Per-process token buckets for the single-event-loop API."""

from collections import OrderedDict
from collections.abc import Hashable
from math import ceil
from time import monotonic

from fastapi import Request

from docwatcher.config import Settings
from docwatcher.exceptions.base import AppError
from docwatcher.observability.metrics import rejected


class RateLimited(AppError):
    status_code = 429
    code = "rate_limited"
    detail = "Too many requests"

    def __init__(self, retry_after: int):
        self.retry_after = retry_after


class Bucket:
    def __init__(self, per_minute: int, capacity: int = 10000):
        if capacity <= 0 or per_minute <= 0:
            raise ValueError("Limits must be positive")
        self.limit = per_minute
        self.capacity = capacity
        self.clients: OrderedDict[Hashable, tuple[float, float]] = OrderedDict()

    def charge(self, key: Hashable, now: float) -> None:
        # A minute without successful requests always refills the bucket.
        while self.clients:
            oldest = next(iter(self.clients.values()))[0]
            if now - oldest < 60:
                break
            self.clients.popitem(last=False)
        if key not in self.clients and len(self.clients) >= self.capacity:
            # Do not let a flood of new identities evict an active limit.
            raise RateLimited(max(1, ceil(oldest + 60 - now)))
        last, tokens = self.clients.get(key, (now, self.limit))
        available = min(self.limit, tokens + (now - last) * self.limit / 60)
        if available < 1:
            raise RateLimited(max(1, ceil((1 - available) * 60 / self.limit)))
        self.clients[key] = (now, available - 1)
        self.clients.move_to_end(key)


class RateLimits:
    def __init__(self, config: Settings):
        self.policies = {
            "api": Bucket(config.api_requests_per_minute),
            "auth": Bucket(config.auth_requests_per_minute),
            "search": Bucket(config.search_requests_per_minute),
            "chat": Bucket(config.chat_requests_per_minute),
        }

    def check(self, policy: str, key: Hashable) -> None:
        try:
            self.policies[policy].charge(key, monotonic())
        except RateLimited:
            rejected.labels(policy).inc()
            raise


def client_address(request: Request) -> str:
    return request.client.host if request.client else "unknown"


async def limit_auth(request: Request) -> None:
    if request.method == "POST" and request.scope["route"].path != "/api/v1/auth/logout":
        request.app.state.limits.check("auth", client_address(request))
