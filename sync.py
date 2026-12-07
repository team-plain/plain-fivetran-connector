import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, Self

from fivetran_connector_sdk import Logging as log
from fivetran_connector_sdk import Operations as op

import queries
from plain_api import (
    Client,
    Permission,
    PermissionDeniedError,
    PlainApiError,
    paginate,
)


@dataclass(frozen=True)
class Table:
    name: str
    primary_key: tuple[str, ...]
    columns: dict[str, str]


# Fivetran caps state at 10 MB and it must never hold secrets or PII, so it keeps only
# the workspace ID, timestamps, table names and page cursors. Cursors encode the sort
# columns, so queries must sort on IDs or timestamps. Changing the stored shape needs
# a new state version and a migration: loading rejects keys it does not know.

Migration = Callable[[dict[str, Any]], dict[str, Any]]


class StateError(ValueError):
    """Unreadable state. Messages never repeat state contents."""


class StateVersionError(StateError):
    """Unreadable state version. Messages name versions, never state contents."""


@dataclass
class HistoricalSyncCursor:
    table: str
    after: str | None

    @classmethod
    def from_dict(cls, raw: object) -> Self:
        fields = _fields(raw, "historical sync cursor", {"table", "after"})
        return cls(fields["table"], fields["after"])

    def to_dict(self) -> dict[str, Any]:
        return {"table": self.table, "after": self.after}


@dataclass
class HistoricalSync:
    started_at: datetime | None = None
    done: list[str] = field(default_factory=list)
    current: HistoricalSyncCursor | None = None

    @classmethod
    def from_dict(cls, raw: object) -> Self:
        fields = _fields(raw, "historical sync", {"started_at", "done", "current"})
        if not isinstance(fields["done"], list):
            raise _shape_error("historical sync")
        started_at, current = fields["started_at"], fields["current"]
        return cls(
            started_at=_parse_time(started_at) if started_at is not None else None,
            done=list(fields["done"]),
            current=HistoricalSyncCursor.from_dict(current)
            if current is not None
            else None,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "started_at": format_time(self.started_at) if self.started_at else None,
            "done": list(self.done),
            "current": self.current.to_dict() if self.current else None,
        }

    def is_done(self, table: str) -> bool:
        return table in self.done

    def cursor(self, table: str) -> str | None:
        if self.current is None or self.current.table != table:
            return None
        return self.current.after

    def record_cursor(self, table: str, after: str | None) -> None:
        self.current = HistoricalSyncCursor(table, after)

    def mark_done(self, table: str) -> None:
        if table not in self.done:
            self.done.append(table)
        if self.current is not None and self.current.table == table:
            self.current = None


@dataclass
class OpenWindow:
    start: datetime
    end: datetime
    after: str | None = None

    @classmethod
    def from_dict(cls, raw: object) -> Self:
        fields = _fields(raw, "open window", {"start", "end", "after"})
        return cls(
            _parse_time(fields["start"]), _parse_time(fields["end"]), fields["after"]
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "start": format_time(self.start),
            "end": format_time(self.end),
            "after": self.after,
        }


@dataclass
class Window:
    synced_to: datetime
    open: OpenWindow | None = None

    @classmethod
    def from_dict(cls, raw: object) -> Self:
        fields = _fields(raw, "window", {"synced_to", "open"})
        open_ = fields["open"]
        return cls(
            _parse_time(fields["synced_to"]),
            OpenWindow.from_dict(open_) if open_ is not None else None,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "synced_to": format_time(self.synced_to),
            "open": self.open.to_dict() if self.open else None,
        }

    def begin_or_resume(self, start: datetime, end: datetime) -> OpenWindow:
        """Open a window, or resume the one an interrupted sync left open.

        The arguments are ignored when a window is already open: a resumed window keeps
        the bounds it started with.
        """
        if self.open is None:
            self.open = OpenWindow(start, end)
        return self.open

    def advance(self, after: str | None) -> None:
        self._require_open().after = after

    def finish(self) -> None:
        # synced_to moves only once every page is read, so a crash never skips rows.
        self.synced_to = self._require_open().end
        self.open = None

    def _require_open(self) -> OpenWindow:
        if self.open is None:
            raise RuntimeError("No open window")
        return self.open


@dataclass
class State:
    workspace_id: str
    historical_sync: HistoricalSync = field(default_factory=HistoricalSync)
    windows: dict[str, Window] = field(default_factory=dict)

    @classmethod
    def load(cls, raw: dict[str, Any]) -> Self:
        fields = _fields(
            migrate(raw),
            "state",
            {
                "state_version",
                "connector_version",
                "workspace_id",
                "historical_sync",
                "windows",
            },
        )
        workspace_id = fields["workspace_id"]
        if not isinstance(workspace_id, str) or not workspace_id.strip():
            raise _shape_error("state")
        if not isinstance(fields["windows"], dict):
            raise _shape_error("state")
        return cls(
            workspace_id=workspace_id,
            historical_sync=HistoricalSync.from_dict(fields["historical_sync"]),
            windows={
                table: Window.from_dict(window)
                for table, window in fields["windows"].items()
            },
        )

    def dump(self, connector_version: str) -> dict[str, Any]:
        return {
            "state_version": STATE_VERSION,
            "connector_version": connector_version,
            "workspace_id": self.workspace_id,
            "historical_sync": self.historical_sync.to_dict(),
            "windows": {table: w.to_dict() for table, w in self.windows.items()},
        }


# MIGRATIONS[i] upgrades version i + 1 to i + 2. Append steps; never edit a released
# one.
MIGRATIONS: tuple[Migration, ...] = ()
STATE_VERSION = 1 + len(MIGRATIONS)


def migrate(raw: dict[str, Any]) -> dict[str, Any]:
    version = raw.get("state_version")
    if type(version) is not int or version < 1:
        raise StateVersionError("Sync state has a missing or invalid state_version")
    if version > STATE_VERSION:
        # Syncing would checkpoint over state this connector cannot read.
        message = (
            f"Sync state is version {version}, but this connector reads up to "
            f"version {STATE_VERSION}."
        )
        writer = raw.get("connector_version")
        if isinstance(writer, str):
            message += f" Redeploy connector {writer} or later."
        raise StateVersionError(message)
    for step in MIGRATIONS[version - 1 :]:
        raw = step(raw)
    return raw


def _fields(raw: object, section: str, keys: set[str]) -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) != keys:
        raise _shape_error(section)
    return raw


def _shape_error(section: str) -> StateError:
    return StateError(f"Sync state has an unexpected {section} shape")


def _parse_time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        # The ValueError repeats the value, so it must not be chained.
        raise StateError("Sync state has an invalid time") from None
    if parsed.tzinfo is None:
        raise StateError("Sync state has a time without a timezone")
    return parsed


def format_time(value: datetime) -> str:
    # astimezone() reads a naive time as the host's local time, shifting the window.
    if value.tzinfo is None:
        raise ValueError("State times must be timezone aware")
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


# Fivetran advises checkpointing no more than about once a minute, since each
# checkpoint flushes everything buffered so far.
CHECKPOINT_INTERVAL = 60.0


class Checkpointer:
    """Saves the sync state on every call, and after a page once `interval` has passed.

    A cursor saved less often only widens what a crash reads again, and upserts make
    that harmless. Moves that must not be lost, such as closing a window, call it
    directly.
    """

    def __init__(
        self,
        save: Callable[[], None],
        interval: float = CHECKPOINT_INTERVAL,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._save = save
        self._interval = interval
        self._clock = clock
        self._last = clock()

    def __call__(self) -> None:
        self._save()
        self._last = self._clock()

    def after_page(self) -> None:
        if self._clock() - self._last >= self._interval:
            self()


# Incremental sync over `updatedAt` windows whose `end` is fixed when they open, so an
# interrupted sync resumes the same window instead of trusting a moving "latest seen"
# value. LAG keeps `end` behind rows still being committed, and OVERLAP starts each
# window before the last one ended, so late rows are still read.

LAG = timedelta(minutes=2)
OVERLAP = timedelta(minutes=5)
# Before any row existed, so a window created after a table's historical sync reads
# every row once. Seeding it from another window's `synced_to` would skip whatever
# changed since the historical sync.
EARLIEST = datetime(2020, 1, 1, tzinfo=UTC)

Page = tuple[list[dict[str, Any]], str | None]
WindowFilter = Callable[[datetime, datetime], dict[str, Any]]


def ensure_window(state: State, name: str) -> Window:
    """Return a window, creating it if a release added it after the historical sync."""
    return state.windows.setdefault(name, Window(EARLIEST))


def datetime_filter(start: datetime, end: datetime) -> dict[str, str]:
    """A `DatetimeFilter` over a window: `after` is inclusive and `before` exclusive.

    Plain rejects fractions of a second finer than a millisecond, so `after` is cut down
    and `before` rounded up to whole seconds. The filter then covers at least the whole
    window, and a row read twice is harmless because upserts repeat safely.
    """
    return {
        "after": format_time(start.replace(microsecond=0)),
        "before": format_time(_ceil_second(end)),
    }


def _ceil_second(value: datetime) -> datetime:
    whole = value.replace(microsecond=0)
    return whole if value == whole else whole + timedelta(seconds=1)


def run_window(
    window: Window,
    fetch: Callable[[datetime, datetime, str | None], Iterable[Page]],
    upsert: Callable[[list[dict[str, Any]]], None],
    save: Checkpointer,
    *,
    now: datetime,
) -> None:
    """Read one window, resuming an interrupted one, and checkpoint as pages arrive.

    `fetch` must read in a stable order that rows cannot leave, such as creation time,
    so a saved cursor stays valid when rows are edited between pages.
    """
    end = now - LAG
    if window.open is None and end <= window.synced_to:
        return
    open_ = window.begin_or_resume(window.synced_to - OVERLAP, end)
    for rows, cursor in fetch(open_.start, open_.end, open_.after):
        upsert(rows)
        # An empty page has no cursor; keep the last one so a resume does not restart.
        if cursor is not None:
            window.advance(cursor)
        save.after_page()
    window.finish()
    save()


# Historical sync: read every table once, resuming where a crash stopped.
# `started_at` is kept only while a historical sync is open, so a table added by a
# later release gets a historical sync of its own that starts from a fresh time.

ReadMore = Callable[[Client, dict[str, Any], datetime | None], Iterator[dict[str, Any]]]


@dataclass(frozen=True)
class NestedTable:
    """A table whose rows arrive on another table's nodes, such as thread events."""

    table: Table
    to_rows: Callable[[dict[str, Any]], list[dict[str, Any]]]
    # Primary keys of nested rows the node shows were removed, to soft delete.
    to_deletes: Callable[[dict[str, Any]], list[dict[str, Any]]] | None = None
    # On when the rows come from the node's paged entries, so each page `read_more`
    # yields adds rows. Off when they come from the node itself and are written once.
    paged: bool = False


@dataclass(frozen=True)
class TableSpec:
    """Everything the historical sync needs to read one table.

    `query` must select a connection field named after the table.
    """

    table: Table
    query: str
    to_row: Callable[[dict[str, Any]], dict[str, Any]]
    permission: Permission
    page_size: int
    # Names of the windows that keep this table current, such as its own and its
    # deletes. Each starts at `started_at` once every table has been read.
    windows: tuple[str, ...]
    # Windows, by name, that find rows `updatedAt` misses. Each turns a window's bounds
    # into the filter that selects its rows, and runs after the `updatedAt` window.
    window_filters: dict[str, WindowFilter] = field(default_factory=dict)
    # Sent as `sortBy` when set. Saved cursors encode the sort columns, so it must
    # name an immutable column and never one that holds personal data.
    sort_by: dict[str, str] | None = None
    # Sent as `filters` when set, so rows outside them are never read.
    filters: dict[str, Any] | None = None
    # Off when the sort order cannot be immutable and free of personal data. No cursor
    # is saved, so an interrupted read starts again, which upserts make harmless.
    resumable: bool = True
    reconcile_every: timedelta | None = None
    # Soft deletes, once a sync ends well, the rows a reconciliation did not read, for
    # tables whose deletions Plain can stop listing.
    reconcile_deletes: bool = False
    # Upserted with each node, wherever the node is read.
    nested: tuple[NestedTable, ...] = ()
    # Yields the node again with each page of nested entries its own page left out:
    # those since the given time, or all when it is None. Each page is written before
    # the next is read, and before the node's page is checkpointed, so a resumed read
    # reads the whole node again.
    read_more: ReadMore | None = None
    # Sent with every read of the table, for arguments of fields inside its nodes.
    variables: dict[str, Any] = field(default_factory=dict)

    @property
    def reconciliation_name(self) -> str:
        return f"{self.table.name}_reconciliation"

    @property
    def historical_name(self) -> str:
        # Names what a historical read covers, so a release that nests a new table
        # reads this one again to fill it, and never resumes a cursor saved without it.
        return "+".join([self.table.name, *(n.table.name for n in self.nested)])


def run_historical_sync(
    client: Client,
    state: State,
    tables: Sequence[TableSpec],
    save: Checkpointer,
    *,
    now: datetime,
) -> None:
    """Read every table not yet done, in the order given, checkpointing as pages arrive.

    Rows are upserted before their cursor is saved, so a crash re-reads the pages since
    the last checkpoint, and upserts make the repeat harmless.
    """
    progress = state.historical_sync
    pending = [spec for spec in tables if not progress.is_done(spec.historical_name)]
    # Tables no earlier historical sync wrote, so this read is their first.
    fresh = {
        spec.table.name for spec in pending if spec.table.name not in state.windows
    }
    if progress.started_at is None:
        if not pending:
            return
        # Saved before the first read: whatever changes while a long historical sync
        # runs then falls inside the first window, which starts here.
        progress.started_at = now
        save()
    started_at = progress.started_at
    for spec in pending:
        _read_table(client, progress, spec, save)
    # With nothing pending, a crash hit the save that closes the historical sync, so
    # only these windows were left to start.
    for spec in tables:
        for name in spec.windows:
            # A table an earlier historical sync wrote can have changed since in ways
            # only an extra window finds, such as a deletion, which reading it again
            # does not undo. `started_at` may be later than that change.
            late = name != spec.table.name and spec.table.name not in fresh
            state.windows.setdefault(name, Window(EARLIEST if late else started_at))
        # Only a table this historical sync read counts as reconciled at its start.
        if spec.reconcile_every is not None and spec in pending:
            state.windows.setdefault(spec.reconciliation_name, Window(started_at))
    progress.started_at = None
    save()


def _read_table(
    client: Client,
    progress: HistoricalSync,
    spec: TableSpec,
    save: Checkpointer,
) -> None:
    name = spec.table.name
    key = spec.historical_name
    variables: dict[str, Any] = {**spec.variables, "after": progress.cursor(key)}
    if spec.sort_by is not None:
        variables["sortBy"] = spec.sort_by
    if spec.filters is not None:
        variables["filters"] = spec.filters
    written: Counter[str] = Counter()
    for nodes, cursor in paginate(
        client,
        spec.query,
        variables,
        [name],
        spec.page_size,
        permission=spec.permission,
    ):
        written.update(upsert_nodes(client, spec, nodes, None))
        # An empty page has no cursor; keep the last one so a resume does not restart.
        if spec.resumable and cursor is not None:
            progress.record_cursor(key, cursor)
        save.after_page()
    progress.mark_done(key)
    save()
    log.info(f"{name}: {row_counts(spec, written)}")


def upsert_nodes(
    client: Client,
    spec: TableSpec,
    nodes: list[dict[str, Any]],
    since: datetime | None,
) -> Counter[str]:
    """Upsert each node and its nested rows, and count the rows written per table.

    A node's further pages are written as they arrive, so memory holds one of them at
    a time however long the node's history is.
    """
    written = Counter({spec.table.name: len(nodes)})
    for node in nodes:
        op.upsert(spec.table.name, spec.to_row(node))
        _upsert_nested(spec, node, written, more=False)
        if spec.read_more is not None:
            for part in spec.read_more(client, node, since):
                _upsert_nested(spec, part, written, more=True)
    return written


def _upsert_nested(
    spec: TableSpec, node: dict[str, Any], written: Counter[str], *, more: bool
) -> None:
    for nested in spec.nested:
        if nested.paged or not more:
            rows = nested.to_rows(node)
            for row in rows:
                op.upsert(nested.table.name, row)
            written[nested.table.name] += len(rows)
        if nested.to_deletes is not None:
            for keys in nested.to_deletes(node):
                op.delete(nested.table.name, keys)


def row_counts(spec: TableSpec, written: Counter[str]) -> str:
    counts = [f"{written[spec.table.name]} rows"]
    counts += [f"{written[n.table.name]} {n.table.name} rows" for n in spec.nested]
    return ", ".join(counts)


def run_updated_windows(
    client: Client,
    state: State,
    tables: Sequence[TableSpec],
    save: Checkpointer,
    *,
    now: datetime,
) -> None:
    """Run each table's `updatedAt` window, which the historical sync has opened.

    Windows that select by another column run after it. One that fails fails the sync,
    since skipping it would hide the rows only it can find.
    """
    for spec in tables:
        name = spec.table.name
        _run(client, spec, name, state.windows[name], _updated_at, save, now)
        for extra, select in spec.window_filters.items():
            _run(client, spec, extra, ensure_window(state, extra), select, save, now)
        _reconcile_if_due(client, spec, state, save, now)


def _reconcile_if_due(
    client: Client,
    spec: TableSpec,
    state: State,
    save: Checkpointer,
    now: datetime,
) -> None:
    if spec.reconcile_every is None:
        return
    name = spec.reconciliation_name
    last = state.windows.get(name)
    if last is not None and now - last.synced_to < spec.reconcile_every:
        return
    # Keep the previous date until the final page. A failed scan replays from page one.
    if spec.reconcile_deletes:
        # Deferred, so it applies only when the sync ends well. A failed sync passes it
        # on, and the next sync replaces it, since the date above has not moved.
        op.truncate(spec.table.name, deferred=True)
    for nodes, _ in _fetch_updated(client, spec, {}, None):
        _upsert(client, spec, name, None, nodes)
        save.after_page()
    if spec.reconcile_deletes:
        # The scan pages by name, so a row renamed past the cursor goes unread. A
        # rename moves `updatedAt`, so reading those rows again keeps them live.
        since = (now - OVERLAP).replace(microsecond=0)
        changed = {"updatedAt": {"after": format_time(since)}}
        for nodes, _ in _fetch_updated(client, spec, changed, None):
            _upsert(client, spec, name, None, nodes)
            save.after_page()
    state.windows[name] = Window(now)
    save()


def _run(
    client: Client,
    spec: TableSpec,
    name: str,
    window: Window,
    select: WindowFilter,
    save: Checkpointer,
    now: datetime,
) -> None:
    run_window(
        window,
        lambda start, end, after: _fetch_updated(
            client, spec, select(start, end), after
        ),
        lambda nodes: _upsert(client, spec, name, _opened_at(window), nodes),
        save,
        now=now,
    )


def _opened_at(window: Window) -> datetime | None:
    # Nodes are written while the window is open, so this is the start it read from.
    return window.open.start if window.open is not None else None


def _updated_at(start: datetime, end: datetime) -> dict[str, Any]:
    return {"updatedAt": datetime_filter(start, end)}


def _fetch_updated(
    client: Client,
    spec: TableSpec,
    filters: dict[str, Any],
    after: str | None,
) -> Iterator[Page]:
    variables: dict[str, Any] = {
        **spec.variables,
        "after": after,
        "filters": {**(spec.filters or {}), **filters},
    }
    if spec.sort_by is not None:
        variables["sortBy"] = spec.sort_by
    for nodes, cursor in paginate(
        client,
        spec.query,
        variables,
        [spec.table.name],
        spec.page_size,
        permission=spec.permission,
    ):
        yield nodes, cursor if spec.resumable else None


def _upsert(
    client: Client,
    spec: TableSpec,
    window: str,
    since: datetime | None,
    nodes: list[dict[str, Any]],
) -> None:
    written = upsert_nodes(client, spec, nodes, since)
    log.info(f"{window}: {row_counts(spec, written)} updated")


# Soft delete the rows Plain has deleted, reading its lists of deletions in windows
# over `deletedAt`. A first sync starts them at `started_at`, since a row deleted
# earlier was never in the warehouse. A connection that already has state has no first
# sync time, so a missing window starts at the earliest time.

DELETED_THREADS = "deleted_threads"
DELETED_CUSTOMERS = "deleted_customers"


@dataclass(frozen=True)
class DeletedFeed:
    """A Plain query that lists deletions, and the table whose rows they remove.

    `query` must take `$filters`, select a connection field named `field`, and select
    `id_field` on each node. A permission failure is followed by `requirement` when it
    is set, for keys that hold the permission on too few rows.
    """

    table: Table
    window: str
    query: str
    field: str
    id_field: str
    permission: str
    page_size: int
    requirement: str | None = None


def run_delete_windows(
    client: Client,
    state: State,
    feeds: Sequence[DeletedFeed],
    save: Checkpointer,
    *,
    now: datetime,
) -> None:
    """Run each feed's window and soft delete the rows it lists.

    A feed that fails fails the sync, since skipping it would leave deleted rows in the
    warehouse.
    """
    for feed in feeds:
        run_window(
            ensure_window(state, feed.window),
            partial(_fetch_deleted, client, feed),
            partial(_delete, feed),
            save,
            now=now,
        )


def _fetch_deleted(
    client: Client,
    feed: DeletedFeed,
    start: datetime,
    end: datetime,
    after: str | None,
) -> Iterator[Page]:
    variables = {"after": after, "filters": {"deletedAt": datetime_filter(start, end)}}
    return _read(client, feed, variables, feed.page_size)


def check_readable(client: Client, feed: DeletedFeed) -> None:
    """Request one page, so a key that cannot read the feed fails before a sync."""
    next(_read(client, feed, {"after": None}, 1), None)


def _read(
    client: Client, feed: DeletedFeed, variables: dict[str, Any], page_size: int
) -> Iterator[Page]:
    try:
        yield from paginate(
            client,
            feed.query,
            variables,
            [feed.field],
            page_size,
            permission=feed.permission,
        )
    except PermissionDeniedError as error:
        if feed.requirement is None:
            raise
        raise PlainApiError(f"{error}. {feed.requirement}") from error


def _delete(feed: DeletedFeed, nodes: list[dict[str, Any]]) -> None:
    for node in nodes:
        op.delete(feed.table.name, {"id": node[feed.id_field]})
    log.info(f"{feed.window}: {len(nodes)} rows deleted")


def sync_deleted_accounts(client: Client, save: Checkpointer) -> None:
    """Replay deleted account IDs, including deletions missed by older releases."""
    for nodes, _ in paginate(
        client,
        queries.DELETED_ACCOUNTS,
        {},
        ["accounts"],
        100,
        permission="account:read",
    ):
        for node in nodes:
            op.delete("accounts", {"id": node["id"]})
        save.after_page()
