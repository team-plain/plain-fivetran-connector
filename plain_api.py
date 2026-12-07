import random
import re
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Self

import requests
from fivetran_connector_sdk import Logging as log

import queries

__version__ = "2.0.1"


DEFAULT_REGION = "uk"

REGION_API_URLS = {
    "uk": "https://core-api.uk.plain.com/graphql/v1",
}

# Whole URLs rather than hosts, so no URL parser can disagree with the HTTP
# client about where the API key is sent.
ALLOWED_API_URLS = frozenset(REGION_API_URLS.values())

# Printable ASCII only, so a mistyped key cannot cause a header error that repeats it.
API_KEY_PATTERN = re.compile(r"plainApiKey_[!-~]+")


class ConfigError(ValueError):
    """Invalid configuration. Messages name the key, never its value."""


@dataclass(frozen=True)
class Config:
    api_key: str = field(repr=False)
    region: str
    api_url: str
    sync_from: date | None
    include_message_bodies: bool = True
    include_internal_notes: bool = False
    include_discussions: bool = False

    @classmethod
    def from_configuration(cls, configuration: dict[str, str]) -> Self:
        # Keys this version does not read are ignored: Fivetran keeps keys
        # across redeploys until they are set to null, so stale ones linger.
        api_key = configuration.get("api_key", "")
        if not api_key:
            raise ConfigError("api_key is required")
        if not API_KEY_PATTERN.fullmatch(api_key):
            raise ConfigError("api_key is not a valid Plain API key")

        region = configuration.get("region", "") or DEFAULT_REGION
        if region not in REGION_API_URLS:
            raise ConfigError(f"region must be one of: {', '.join(REGION_API_URLS)}")

        return cls(
            api_key=api_key,
            region=region,
            api_url=REGION_API_URLS[region],
            sync_from=_parse_sync_from(configuration.get("sync_from", "")),
            include_message_bodies=_parse_toggle(
                configuration, "include_message_bodies", default=True
            ),
            include_internal_notes=_parse_toggle(
                configuration, "include_internal_notes", default=False
            ),
            include_discussions=_parse_toggle(
                configuration, "include_discussions", default=False
            ),
        )


def _parse_sync_from(value: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        # The ValueError repeats the value, so it must not be chained.
        raise ConfigError("sync_from must be an ISO date such as 2026-01-31") from None


def _parse_toggle(configuration: dict[str, str], key: str, *, default: bool) -> bool:
    # A setup form toggle has no default of its own, and `fivetran configuration`
    # writes an empty value for one left blank.
    value = configuration.get(key, "").strip().lower()
    if not value:
        return default
    if value not in ("true", "false"):
        raise ConfigError(f"{key} must be true or false")
    return value == "true"


RATE_PER_MINUTE = 250
STEP_DOWN = 0.8
MIN_RATE_PER_MINUTE = 10


class Pacer:
    """Spaces request starts evenly, so no 60 second window exceeds the rate."""

    def __init__(
        self,
        rate_per_minute: float = RATE_PER_MINUTE,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._ceiling = rate_per_minute
        self._recover_after = 0.0
        self.rate_per_minute = rate_per_minute
        self._clock = clock
        self._sleep = sleep
        self._next_start = 0.0
        self._last_start = 0.0

    def wait(self) -> None:
        now = self._clock()
        start = max(now, self._next_start)
        if start > now:
            self._sleep(start - now)
        self._last_start = start
        self._next_start = start + 60 / self.rate_per_minute

    def step_down(self) -> None:
        self._recover_after = self._clock() + 60
        floor = min(MIN_RATE_PER_MINUTE, self.rate_per_minute)
        self.rate_per_minute = max(floor, self.rate_per_minute * STEP_DOWN)

    def on_success(
        self, limit: int | None, remaining: int | None, reset_in: float | None
    ) -> None:
        """Pace the next request against the quota shared with other API clients."""
        now = self._clock()
        ceiling = (
            min(self._ceiling, limit)
            if limit is not None and limit > 0
            else self._ceiling
        )
        self.rate_per_minute = min(self.rate_per_minute, ceiling)
        if now >= self._recover_after and self.rate_per_minute < ceiling:
            self.rate_per_minute = min(ceiling, self.rate_per_minute / STEP_DOWN)
            self._recover_after = now + 60
        self._next_start = self._last_start + 60 / self.rate_per_minute
        if reset_in is not None and remaining is not None:
            quota_delay = reset_in / max(remaining, 1)
            self._next_start = max(self._next_start, now + quota_delay)


USER_AGENT = (
    f"plain-fivetran-connector/{__version__} "
    "(+github.com/team-plain/plain-fivetran-connector)"
)
# The gateway gives up after 30s, so the read timeout lets its 504 arrive first.
TIMEOUT = (10, 35)
MAX_RETRIES = 6
MAX_RATE_LIMIT_WAIT = 15 * 60
MIN_PAGE_SIZE = 10

# A permission, or a tuple of permissions that the request needs all of.
Permission = str | tuple[str, ...]


class PlainApiError(RuntimeError):
    """A failed API call. Messages never contain the API key or response bodies."""


class AuthenticationError(PlainApiError):
    def __init__(self) -> None:
        super().__init__(
            "Plain rejected the API key because it is invalid or revoked. "
            "Update api_key under Settings, Edit connection"
        )


class PermissionDeniedError(PlainApiError):
    def __init__(self, permission: Permission | None, *, ip_hint: bool = False) -> None:
        names = (permission,) if isinstance(permission, str) else permission or ()
        which = " or ".join(f'"{name}"' for name in names) or "a required"
        message = f"Plain denied the request: the API key lacks {which} permission"
        if ip_hint:
            # A bare 403 does not say whether the key or the caller's IP was refused.
            message += ", or the request came from an IP address the key does not allow"
        super().__init__(message)


class RateLimitError(PlainApiError): ...


class ServerError(PlainApiError): ...


class GraphQLQueryError(PlainApiError): ...


class PageTooLargeError(PlainApiError):
    """The query timed out; the caller should retry with `page_size`."""

    def __init__(self, page_size: int) -> None:
        super().__init__(f"Plain timed out; retry with a page size of {page_size}")
        self.page_size = page_size


class Client:
    def __init__(
        self,
        config: Config,
        *,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], float] = time.time,
        pacer: Pacer | None = None,
    ) -> None:
        # Config validates the URL already; checking again keeps the key from
        # reaching another host if a Config is built by hand.
        if config.api_url not in ALLOWED_API_URLS:
            raise ConfigError("api_url is not an allowed Plain API URL")
        self._url = config.api_url
        self._sleep = sleep
        self._now = now
        self._pacer = pacer or Pacer(sleep=sleep)
        self._session = requests.Session()
        self._session.headers.update(
            {"Authorization": f"Bearer {config.api_key}", "User-Agent": USER_AGENT}
        )

    def workspace_id(self) -> str:
        workspace = self.execute(queries.MY_WORKSPACE).get("myWorkspace")
        value = workspace.get("id") if isinstance(workspace, dict) else None
        if not isinstance(value, str) or not value.strip():
            raise PlainApiError(
                "Plain did not return the workspace ID for this API key"
            )
        return value

    def execute(
        self,
        query: str,
        variables: dict[str, Any] | None = None,
        *,
        permission: Permission | None = None,
    ) -> dict[str, Any]:
        """Run a query and return its data, or raise. Never returns a partial page."""
        variables = variables or {}
        waited = 0.0
        retries = 0
        while True:
            self._pacer.wait()
            try:
                response = self._session.post(
                    self._url,
                    json={"query": query, "variables": variables},
                    timeout=TIMEOUT,
                    # The API never redirects, so a redirect is an error to surface.
                    allow_redirects=False,
                )
            except requests.ReadTimeout:
                failure, timed_out = "read timeout", True
            except (requests.ConnectionError, requests.exceptions.ChunkedEncodingError):
                failure, timed_out = "connection error", False
            else:
                status = response.status_code
                if status == 429:
                    self._pacer.step_down()
                    waited += self._wait_out_rate_limit(response, waited)
                    continue
                if status < 500:
                    data = _data(response, permission)
                    remaining = _quota_count(response, "x-ratelimit-remaining")
                    reset_in = self._reset_delay(response)
                    if (
                        remaining is not None
                        and reset_in is not None
                        and reset_in / max(remaining, 1) > MAX_RATE_LIMIT_WAIT
                    ):
                        raise RateLimitError(
                            "Plain quota requires more than 15 minutes between requests"
                        )
                    self._pacer.on_success(
                        _quota_count(response, "x-ratelimit-limit"), remaining, reset_in
                    )
                    return data
                failure, timed_out = f"HTTP {status}", status == 504

            size = variables.get("first")
            if timed_out and isinstance(size, int) and size > MIN_PAGE_SIZE:
                raise PageTooLargeError(max(MIN_PAGE_SIZE, size // 2))
            if retries == MAX_RETRIES:
                raise ServerError(f"Plain API failed after {MAX_RETRIES} retries")
            delay = 2**retries
            retries += 1
            log.warning(f"Plain API {failure}; retrying in up to {delay}s")
            # Jitter keeps parallel connectors from retrying in lockstep.
            self._sleep(random.uniform(delay / 2, delay))

    def _reset_delay(self, response: requests.Response) -> float | None:
        try:
            reset = datetime.fromisoformat(response.headers["x-ratelimit-reset"])
            if reset.tzinfo is not None:
                return max(0.0, reset.timestamp() - self._now())
        except (KeyError, ValueError, OverflowError):
            pass
        return None

    def _wait_out_rate_limit(self, response: requests.Response, waited: float) -> float:
        try:
            wait = max(1, int(response.headers["Retry-After"]))
        except (KeyError, ValueError):
            wait = 0
        reset_in = self._reset_delay(response)
        if reset_in is not None:
            wait = max(1, wait, reset_in + random.uniform(0, 1))
        if not wait:
            wait = 60 - self._now() % 60 + random.uniform(1, 5)
        if waited + wait > MAX_RATE_LIMIT_WAIT:
            raise RateLimitError("Plain rate limit did not clear within 15 minutes")
        log.warning(f"Plain API rate limit reached; waiting {wait:.0f}s")
        self._sleep(wait)
        return wait


def _quota_count(response: requests.Response, header: str) -> int | None:
    try:
        value = int(response.headers[header])
        return value if value >= 0 else None
    except (KeyError, ValueError):
        return None


def _data(response: requests.Response, permission: Permission | None) -> dict[str, Any]:
    status = response.status_code
    if status == 401:
        raise AuthenticationError()
    if status == 403:
        raise PermissionDeniedError(permission, ip_hint=True)
    if status != 200:
        raise PlainApiError(f"Plain API returned HTTP {status}")
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict) and body.get("errors"):
        raise _query_error(body["errors"], permission)
    if not isinstance(body, dict) or not isinstance(body.get("data"), dict):
        raise PlainApiError("Plain API returned an unexpected response")
    return body["data"]


def _query_error(
    errors: list[dict[str, Any]], permission: Permission | None
) -> PlainApiError:
    codes = [(error.get("extensions") or {}).get("code") for error in errors]
    if "UNAUTHENTICATED" in codes:
        return AuthenticationError()
    if "FORBIDDEN" in codes:
        return PermissionDeniedError(permission)
    # Error messages can repeat input values, so only codes and paths are kept.
    summary = "; ".join(
        f"{code} at {'.'.join(map(str, error.get('path') or []))}"
        for code, error in list(zip(codes, errors, strict=True))[:5]
    )
    return GraphQLQueryError(f"Plain API returned GraphQL errors: {summary}")


class CursorError(PlainApiError):
    """A page said more data follows but gave no cursor that moves past this page."""


def paginate(
    client: Client,
    query: str,
    variables: dict[str, Any],
    path: Sequence[str],
    page_size: int,
    *,
    permission: Permission | None = None,
) -> Iterator[tuple[list[dict[str, Any]], str | None]]:
    """Yield each page's nodes and end cursor; checkpoint with the cursor after use."""
    after = variables.get("after")
    while True:
        try:
            data = client.execute(
                query,
                {**variables, "first": page_size, "after": after},
                permission=permission,
            )
        except PageTooLargeError as error:
            page_size = error.page_size
            continue
        nodes, end, has_next = _page(data, path)
        # Checked before yielding so a stuck cursor never gets its page processed twice.
        if has_next and (end is None or end == after):
            raise CursorError(f"Cursor did not advance on {'.'.join(path)}")
        yield nodes, end
        if not has_next:
            return
        after = end


def _page(
    data: dict[str, Any], path: Sequence[str]
) -> tuple[list[dict[str, Any]], str | None, bool]:
    try:
        connection: Any = data
        for key in path:
            connection = connection[key]
        nodes = [edge["node"] for edge in connection["edges"]]
        info = connection["pageInfo"]
        return nodes, info["endCursor"], bool(info["hasNextPage"])
    except (KeyError, TypeError):
        raise PlainApiError("Plain API returned an unexpected response") from None
