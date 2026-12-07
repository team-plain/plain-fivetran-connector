import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any

from fivetran_connector_sdk import ConfigurationForm, Connector, Test, form_field
from fivetran_connector_sdk import Logging as log
from fivetran_connector_sdk import Operations as op

import queries
from plain_api import (
    REGION_API_URLS,
    Client,
    Config,
    ConfigError,
    PlainApiError,
    __version__,
    paginate,
)
from sync import (
    DELETED_CUSTOMERS,
    DELETED_THREADS,
    Checkpointer,
    DeletedFeed,
    NestedTable,
    Page,
    State,
    StateError,
    Table,
    TableSpec,
    check_readable,
    datetime_filter,
    ensure_window,
    format_time,
    run_delete_windows,
    run_historical_sync,
    run_updated_windows,
    run_window,
    sync_deleted_accounts,
)

if TYPE_CHECKING:
    from fivetran_connector_sdk_cli.test import TestResponse


# Every table the connector writes. Changing a primary key means every deployment
# drops the table and resyncs, and a narrower type fails its sync.

STRING = "STRING"
INT = "INT"
JSON = "JSON"
UTC_DATETIME = "UTC_DATETIME"


THREADS = Table(
    "threads",
    ("id",),
    {
        "id": STRING,
        "ref": STRING,
        "external_id": STRING,
        "title": STRING,
        "status": STRING,
        "status_changed_at": UTC_DATETIME,
        "priority": INT,
        "channel": STRING,
        "customer_id": STRING,
        "account_id": STRING,
        "tier_id": STRING,
        "assignee_type": STRING,
        "assignee_id": STRING,
        "assigned_at": UTC_DATETIME,
        "ai_agent_status": STRING,
        "first_inbound_message_at": UTC_DATETIME,
        "first_outbound_message_at": UTC_DATETIME,
        "last_inbound_message_at": UTC_DATETIME,
        "last_outbound_message_at": UTC_DATETIME,
        "sla_first_response_status": STRING,
        "sla_next_response_status": STRING,
        "sla_first_resolution_status": STRING,
        "sla_total_resolution_status": STRING,
        "csat_rating": INT,
        "csat_sentiment": STRING,
        "csat_comment": STRING,
        "csat_responded_at": UTC_DATETIME,
        "label_type_ids": JSON,
        "created_at": UTC_DATETIME,
        "updated_at": UTC_DATETIME,
    },
)

# `entry` holds the fields of the entry's type, named as in Plain's API.
THREAD_EVENTS = Table(
    "thread_events",
    ("id",),
    {
        "id": STRING,
        "thread_id": STRING,
        "customer_id": STRING,
        "occurred_at": UTC_DATETIME,
        "entry_type": STRING,
        "actor_type": STRING,
        "actor_id": STRING,
        "entry": JSON,
    },
)

THREAD_LABELS = Table(
    "thread_labels",
    ("thread_id", "label_type_id"),
    {
        "thread_id": STRING,
        "label_type_id": STRING,
        "label_type_name": STRING,
        "label_id": STRING,
        "added_at": UTC_DATETIME,
    },
)

CUSTOMERS = Table(
    "customers",
    ("id",),
    {
        "id": STRING,
        "external_id": STRING,
        "email": STRING,
        "marked_as_spam_at": UTC_DATETIME,
        "created_at": UTC_DATETIME,
        "updated_at": UTC_DATETIME,
    },
)

ACCOUNTS = Table(
    "accounts",
    ("id",),
    {
        "id": STRING,
        "external_id": STRING,
        "name": STRING,
        "primary_domain": STRING,
        "tier_id": STRING,
        "created_at": UTC_DATETIME,
        "updated_at": UTC_DATETIME,
    },
)

# Only finished runs, so `completed_at` is set on every row.
WORKFLOW_EXECUTIONS = Table(
    "workflow_executions",
    ("id",),
    {
        "id": STRING,
        "workflow_id": STRING,
        "triggered_by": STRING,
        "execution_status": STRING,
        "error_message": STRING,
        "started_at": UTC_DATETIME,
        "completed_at": UTC_DATETIME,
        "execution_duration_ms": INT,
        "entity_type": STRING,
        "entity_id": STRING,
        "manually_triggered_by_type": STRING,
        "manually_triggered_by_id": STRING,
    },
)

USERS = Table(
    "users",
    ("id",),
    {
        "id": STRING,
        "email": STRING,
        "created_at": UTC_DATETIME,
        "updated_at": UTC_DATETIME,
    },
)

TABLES = (
    THREADS,
    THREAD_EVENTS,
    THREAD_LABELS,
    CUSTOMERS,
    ACCOUNTS,
    WORKFLOW_EXECUTIONS,
    USERS,
)


def fivetran_schema() -> list[dict[str, object]]:
    return [
        {
            "table": table.name,
            "primary_key": list(table.primary_key),
            "columns": dict(table.columns),
        }
        for table in TABLES
    ]


def account_row(node: dict[str, Any]) -> dict[str, Any]:
    tier = node["tier"]
    return {
        "id": node["id"],
        "external_id": node["externalId"],
        "name": node["name"],
        "primary_domain": node["primaryDomain"],
        "tier_id": tier["id"] if tier else None,
        "created_at": node["createdAt"]["iso8601"],
        "updated_at": node["updatedAt"]["iso8601"],
    }


def customer_row(node: dict[str, Any]) -> dict[str, Any]:
    spam = node["markedAsSpamAt"]
    return {
        "id": node["id"],
        "external_id": node["externalId"],
        "email": node["email"]["email"],
        "marked_as_spam_at": spam["iso8601"] if spam else None,
        "created_at": node["createdAt"]["iso8601"],
        "updated_at": node["updatedAt"]["iso8601"],
    }


SLA_TYPE_PREFIX = "ServiceLevelAgreementStatusDetail"


def thread_row(node: dict[str, Any]) -> dict[str, Any]:
    assignee = node["assignedTo"]
    sla = node["serviceLevelAgreementStatusSummary"]
    survey = node["surveyResponse"] or {}
    return {
        "id": node["id"],
        "ref": node["ref"],
        "external_id": node["externalId"],
        "title": node["title"],
        "status": node["status"],
        "status_changed_at": _time(node["statusChangedAt"]),
        "priority": node["priority"],
        "channel": node["channel"],
        "customer_id": node["customer"]["id"],
        "account_id": _id(node["account"]),
        "tier_id": _id(node["tier"]),
        "assignee_type": None if assignee is None else assignee["__typename"],
        "assignee_id": _id(assignee),
        "assigned_at": _time(node["assignedAt"]),
        "ai_agent_status": node["agentStatus"],
        "first_inbound_message_at": _message_time(node["firstInboundMessageInfo"]),
        "first_outbound_message_at": _message_time(node["firstOutboundMessageInfo"]),
        "last_inbound_message_at": _message_time(node["lastInboundMessageInfo"]),
        "last_outbound_message_at": _message_time(node["lastOutboundMessageInfo"]),
        "sla_first_response_status": _sla_status(sla["firstResponseTime"]),
        "sla_next_response_status": _sla_status(sla["nextResponseTime"]),
        "sla_first_resolution_status": _sla_status(sla["firstResolutionTime"]),
        "sla_total_resolution_status": _sla_status(sla["totalResolutionTime"]),
        "csat_rating": survey.get("rating"),
        "csat_sentiment": survey.get("sentiment"),
        "csat_comment": survey.get("comment"),
        "csat_responded_at": _time(survey.get("respondedAt")),
        # Sorted so an unchanged label set always produces the same cell.
        "label_type_ids": sorted(label["labelType"]["id"] for label in node["labels"]),
        "created_at": _time(node["createdAt"]),
        "updated_at": _time(node["updatedAt"]),
    }


def _id(node: dict[str, str] | None) -> str | None:
    return None if node is None else node["id"]


def _time(value: dict[str, str] | None) -> str | None:
    return None if value is None else value["iso8601"]


def _message_time(info: dict[str, dict[str, str]] | None) -> str | None:
    return None if info is None else _time(info["timestamp"])


def _sla_status(detail: dict[str, str] | None) -> str | None:
    if detail is None:
        return None
    return enum_value(detail["__typename"].removeprefix(SLA_TYPE_PREFIX))


def enum_value(name: str) -> str:
    """Name a union member as the enum value it stands for, e.g. MS_TEAMS_MESSAGE."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name).upper()


# The query aliases fields that two entry types name alike but type differently.
ENTRY_FIELD_ALIASES = {
    "chatText": "text",
    "slaPreviousStatus": "previousStatus",
    "slaNextStatus": "nextStatus",
    "discussionMessageType": "type",
}

# Merged thread messages hold no text of their own. Notes keep their text, since
# include_internal_notes decides whether they sync.
MESSAGE_BODY_FIELDS = {
    "CHAT": ("text",),
    "CUSTOM": ("components",),
    "DISCORD_MESSAGE": ("markdownContent",),
    "EMAIL": ("textContent",),
    "HELP_CENTER_AI_CONVERSATION_MESSAGE": ("markdown",),
    "MS_TEAMS_MESSAGE": ("text",),
    "SLACK_MESSAGE": ("text",),
    "SLACK_REPLY": ("text",),
    "THREAD_DISCUSSION_MESSAGE": ("text",),
}


def thread_event_rows(
    thread: dict[str, Any], *, message_bodies: bool = True
) -> list[dict[str, Any]]:
    edges = thread["timelineEntries"]["edges"]
    return [
        thread_event_row(edge["node"], message_bodies=message_bodies) for edge in edges
    ]


def thread_event_row(
    node: dict[str, Any], *, message_bodies: bool = True
) -> dict[str, Any]:
    entry = node["entry"]
    actor_type, actor_id = split_actor(node["actor"])
    entry_type = enum_value(entry["__typename"].removesuffix("Entry"))
    fields = {
        ENTRY_FIELD_ALIASES.get(key, key): _iso_times(value)
        for key, value in entry.items()
        if key != "__typename"
    }
    if not message_bodies:
        fields.update(dict.fromkeys(MESSAGE_BODY_FIELDS.get(entry_type, ()), None))
    return {
        "id": node["id"],
        "thread_id": node["threadId"],
        "customer_id": node["customerId"],
        "occurred_at": node["timestamp"]["iso8601"],
        "entry_type": entry_type,
        "actor_type": actor_type,
        "actor_id": actor_id,
        "entry": fields,
    }


def split_actor(actor: dict[str, str]) -> tuple[str, str | None]:
    actor_id = next((v for k, v in actor.items() if k != "__typename"), None)
    return actor["__typename"].removesuffix("Actor"), actor_id


def _iso_times(value: object) -> object:
    if isinstance(value, dict):
        if value.keys() == {"iso8601"}:
            return value["iso8601"]
        return {key: _iso_times(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_iso_times(item) for item in value]
    return value


def thread_label_rows(thread: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "thread_id": thread["id"],
            "label_type_id": label["labelType"]["id"],
            "label_type_name": label["labelType"]["name"],
            "label_id": label["id"],
            "added_at": label["createdAt"]["iso8601"],
        }
        for label in thread["labels"]
    ]


def removed_thread_label_keys(thread: dict[str, Any]) -> list[dict[str, Any]]:
    """Keys of the labels the thread's timeline shows removed and not added back.

    A removal moves the thread's `updatedAt`, so the read that finds the change also
    reads its timeline entry, and no state is kept per thread.
    """
    current = {label["labelType"]["id"] for label in thread["labels"]}
    removed = {
        label["labelType"]["id"]
        for edge in thread["timelineEntries"]["edges"]
        if edge["node"]["entry"]["__typename"] == "ThreadLabelsChangedEntry"
        for label in edge["node"]["entry"]["previousLabels"]
    }
    return [
        {"thread_id": thread["id"], "label_type_id": label_type_id}
        for label_type_id in sorted(removed - current)
    ]


def workflow_execution_row(node: dict[str, Any]) -> dict[str, Any]:
    actor = node["manuallyTriggeredBy"]
    actor_type, actor_id = (None, None) if actor is None else split_actor(actor)
    return {
        "id": node["id"],
        "workflow_id": node["workflowId"],
        "triggered_by": node["triggeredBy"],
        "execution_status": node["executionStatus"],
        "error_message": node["errorMessage"],
        "started_at": _time(node["startedAt"]),
        "completed_at": _time(node["completedAt"]),
        "execution_duration_ms": node["executionDurationMs"],
        "entity_type": node["entityType"],
        "entity_id": node["entityId"],
        "manually_triggered_by_type": actor_type,
        "manually_triggered_by_id": actor_id,
    }


def user_row(node: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": node["id"],
        "email": node["email"],
        "created_at": node["createdAt"]["iso8601"],
        "updated_at": node["updatedAt"]["iso8601"],
    }


# Every `TimelineEntryType` in Plain's API. Timelines are read with this list, less the
# content that is turned off, so a type Plain adds later is synced once it is listed.
ENTRY_TYPES = (
    "HELP_CENTER_AI_CONVERSATION_MESSAGE",
    "CHAT",
    "CUSTOM",
    "EMAIL",
    "LINEAR_ISSUE_THREAD_LINK_STATE_TRANSITIONED",
    "NOTE",
    "THREAD_ASSIGNMENT_TRANSITIONED",
    "THREAD_ADDITIONAL_ASSIGNEES_TRANSITIONED",
    "THREAD_STATUS_TRANSITIONED",
    "THREAD_PRIORITY_CHANGED",
    "THREAD_SERVICE_LEVEL_AGREEMENT_POLICY_CHANGED",
    "THREAD_EVENT",
    "CUSTOMER_EVENT",
    "SLACK_MESSAGE",
    "SLACK_REPLY",
    "MS_TEAMS_MESSAGE",
    "MERGED_THREAD_MESSAGE",
    "DISCORD_MESSAGE",
    "THREAD_LABELS_CHANGED",
    "THREAD_DISCUSSION",
    "THREAD_DISCUSSION_MESSAGE",
    "THREAD_DISCUSSION_RESOLVED",
    "SERVICE_LEVEL_AGREEMENT_STATUS_TRANSITIONED",
    "THREAD_LINK_CREATED",
    "THREAD_LINK_UPDATED",
    "THREAD_LINK_DELETED",
    "THREAD_LINK_TARGET_CREATED",
    "THREAD_LINK_TARGET_DELETED",
    "CUSTOMER_SURVEY_REQUESTED",
)


@dataclass(frozen=True)
class OptionalContent:
    setting: str
    description: str
    entry_types: tuple[str, ...]
    # Plain returns every entry type to a key with timeline:read. These are checked as
    # well, so a key whose admin left them out never syncs this content.
    permissions: tuple[str, ...]

    def enabled(self, config: Config) -> bool:
        return bool(getattr(config, self.setting))


OPTIONAL_CONTENT = (
    OptionalContent(
        setting="include_internal_notes",
        description="internal notes",
        entry_types=("NOTE",),
        permissions=("note:read",),
    ),
    OptionalContent(
        setting="include_discussions",
        description="discussions",
        entry_types=(
            "THREAD_DISCUSSION",
            "THREAD_DISCUSSION_MESSAGE",
            "THREAD_DISCUSSION_RESOLVED",
        ),
        permissions=("threadDiscussion:read", "threadDiscussionMessage:read"),
    ),
)


def timeline_filters(config: Config) -> dict[str, Any]:
    """The `ThreadTimelineEntriesFilter` that leaves out content that is turned off."""
    excluded = {
        entry_type
        for content in OPTIONAL_CONTENT
        if not content.enabled(config)
        for entry_type in content.entry_types
    }
    return {"entryTypes": [t for t in ENTRY_TYPES if t not in excluded]}


def granted_permissions(client: Client) -> set[str]:
    return set(client.execute(queries.MY_PERMISSIONS)["myPermissions"]["permissions"])


def unreadable_content(
    config: Config, granted: set[str]
) -> list[tuple[OptionalContent, list[str]]]:
    unreadable = []
    for content in OPTIONAL_CONTENT:
        missing = [name for name in content.permissions if name not in granted]
        if content.enabled(config) and missing:
            unreadable.append((content, missing))
    return unreadable


def skipped_message(content: OptionalContent, missing: list[str]) -> str:
    return (
        f"{content.setting} is on, but the API key lacks {' and '.join(missing)}, "
        f"so {content.description} are not synced. Grant "
        f"{'them' if len(missing) > 1 else 'it'} to the key, or turn "
        f"{content.setting} off."
    )


def readable_content(client: Client, config: Config) -> Config:
    """Turn off, with a warning, any content the API key lacks permissions for."""
    if not any(content.enabled(config) for content in OPTIONAL_CONTENT):
        return config
    unreadable = unreadable_content(config, granted_permissions(client))
    for content, missing in unreadable:
        op.warning(skipped_message(content, missing))
    return replace(config, **{content.setting: False for content, _ in unreadable})


THREADS_PAGE_SIZE = 50
TIMELINE_PAGE_SIZE = 50
THREADS_PERMISSION = "thread:read"
TIMELINE_PERMISSION = "timeline:read"
# Answering a survey does not move a thread's `updatedAt`, so this window selects
# threads by when their survey was answered.
THREADS_CSAT = "threads_csat"
# `threads` cannot sort by `updatedAt`, so every read pages by creation time, which
# never changes, and the windows only select rows.
SORT_BY = {"field": "CREATED_AT", "direction": "ASC"}


def threads_spec(config: Config) -> TableSpec:
    filters = timeline_filters(config)
    return TableSpec(
        table=THREADS,
        query=queries.THREADS,
        to_row=thread_row,
        permission=(THREADS_PERMISSION, TIMELINE_PERMISSION),
        page_size=THREADS_PAGE_SIZE,
        windows=(THREADS.name, THREADS_CSAT, DELETED_THREADS),
        window_filters={THREADS_CSAT: _answered_between},
        sort_by=SORT_BY,
        filters=_created_filter(config) or None,
        nested=(
            NestedTable(
                THREAD_EVENTS,
                TimelineRows(message_bodies=config.include_message_bodies),
                paged=True,
            ),
            NestedTable(
                THREAD_LABELS,
                thread_label_rows,
                to_deletes=removed_thread_label_keys,
            ),
        ),
        read_more=TimelineReadBack(filters),
        variables={"timelineFilters": filters},
    )


# Callable dataclasses rather than closures, so two specs built from the same
# configuration compare equal.
@dataclass(frozen=True)
class TimelineRows:
    message_bodies: bool

    def __call__(self, thread: dict[str, Any]) -> list[dict[str, Any]]:
        return thread_event_rows(thread, message_bodies=self.message_bodies)


@dataclass(frozen=True)
class TimelineReadBack:
    # The same filters as the thread's own page, so its cursor carries on.
    filters: dict[str, Any]

    def __call__(
        self, client: Client, thread: dict[str, Any], since: datetime | None
    ) -> Iterator[dict[str, Any]]:
        # Entries come newest first, so paging stops at the first page that reaches
        # back before `since`, or at the oldest entry when there is no `since`.
        timeline = thread["timelineEntries"]
        if not timeline["pageInfo"]["hasNextPage"] or _reaches(
            timeline["edges"], since
        ):
            return
        variables = {
            "threadId": thread["id"],
            "after": timeline["pageInfo"]["endCursor"],
            "filters": self.filters,
        }
        for nodes, _ in paginate(
            client,
            queries.THREAD_TIMELINE,
            variables,
            ["thread", "timelineEntries"],
            TIMELINE_PAGE_SIZE,
            permission=(THREADS_PERMISSION, TIMELINE_PERMISSION),
        ):
            edges = [{"node": node} for node in nodes]
            yield {**thread, "timelineEntries": {"edges": edges}}
            if _reaches(edges, since):
                return


def _reaches(edges: list[dict[str, Any]], since: datetime | None) -> bool:
    if since is None or not edges:
        return False
    return datetime.fromisoformat(edges[-1]["node"]["timestamp"]["iso8601"]) < since


def _answered_between(start: datetime, end: datetime) -> dict[str, Any]:
    return {"surveyResponse": {"responseAt": datetime_filter(start, end)}}


def _created_filter(config: Config) -> dict[str, Any]:
    if config.sync_from is None:
        return {}
    start = datetime.combine(config.sync_from, time.min, UTC)
    return {"createdAt": {"after": format_time(start)}}


CUSTOMER_RECONCILIATION_INTERVAL = timedelta(days=7)
ACCOUNT_RECONCILIATION_INTERVAL = timedelta(days=1)


def tables(config: Config) -> tuple[TableSpec, ...]:
    # Smallest first, so small tables reach the warehouse before the largest finishes.
    # Users are not listed: they are replaced in full on every sync, and a resume that
    # skipped pages already read would soft delete the users on them.
    return (
        # Customers sort only by name, and accounts by name unless told otherwise.
        # Cursors encode the sort columns and state holds no personal data, so
        # neither table saves one and an interrupted read starts again.
        TableSpec(
            table=ACCOUNTS,
            query=queries.ACCOUNTS,
            to_row=account_row,
            permission="account:read",
            page_size=100,
            windows=(ACCOUNTS.name,),
            filters={"isDeleted": False},
            # Plain can erase an account soon after marking it deleted, so it may never
            # be listed as deleted. Reading every active account finds those.
            reconcile_every=ACCOUNT_RECONCILIATION_INTERVAL,
            reconcile_deletes=True,
            resumable=False,
        ),
        TableSpec(
            table=CUSTOMERS,
            query=queries.CUSTOMERS,
            to_row=customer_row,
            permission="customer:read",
            page_size=100,
            windows=(CUSTOMERS.name, DELETED_CUSTOMERS),
            # An import can give a new customer an updatedAt from years ago.
            reconcile_every=CUSTOMER_RECONCILIATION_INTERVAL,
            resumable=False,
        ),
        threads_spec(config),
    )


def deleted_feeds() -> tuple[DeletedFeed, ...]:
    return (
        DeletedFeed(
            table=THREADS,
            window=DELETED_THREADS,
            query=queries.DELETED_THREADS,
            field="deletedThreads",
            id_field="threadId",
            permission=THREADS_PERMISSION,
            page_size=100,
        ),
        DeletedFeed(
            table=CUSTOMERS,
            window=DELETED_CUSTOMERS,
            query=queries.DELETED_CUSTOMERS,
            field="deletedCustomers",
            id_field="customerId",
            permission="customer:read",
            page_size=100,
            requirement=(
                'Plain lists deleted customers only to a key with "customer:read" '
                "on every customer, not only some of them. Without the list, "
                "customers deleted in Plain would stay in your warehouse."
            ),
        ),
    )


USERS_PAGE_SIZE = 100


def sync_users(client: Client) -> None:
    """Replace the users table with the active users in this read.

    Deferred, so a sync that fails part way deletes nothing. Users have no cursor
    in state because a failed run starts the whole table again.
    """
    op.truncate(USERS.name, deferred=True)
    count = 0
    for nodes, _ in paginate(
        client, queries.USERS, {}, ["users"], USERS_PAGE_SIZE, permission="user:read"
    ):
        for node in nodes:
            if not node["isDeleted"]:
                op.upsert(USERS.name, user_row(node))
                count += 1
    log.info(f"users: {count} rows")


# Plain lists only runs that finished inside the filter, ordered by `completedAt` then
# ID. Neither changes, so a run arrives once with its final status and a saved cursor
# stays valid. A run can become visible shortly after its `completedAt`; the window's
# lag and overlap cover that.

WORKFLOW_EXECUTIONS_PERMISSION = "workflowRule:read"
WORKFLOW_EXECUTIONS_PAGE_SIZE = 100


def sync_workflow_executions(
    client: Client, state: State, save: Checkpointer, *, now: datetime
) -> None:
    """Upsert the runs that finished since the previous sync."""
    run_window(
        ensure_window(state, WORKFLOW_EXECUTIONS.name),
        partial(_fetch_workflow_executions, client),
        _upsert_workflow_executions,
        save,
        now=now,
    )


def completed_between(start: datetime, end: datetime) -> dict[str, Any]:
    return {"completedAt": datetime_filter(start, end)}


def _fetch_workflow_executions(
    client: Client, start: datetime, end: datetime, after: str | None
) -> Iterator[Page]:
    return paginate(
        client,
        queries.WORKFLOW_EXECUTIONS,
        {"after": after, "filters": completed_between(start, end)},
        ["workflowExecutionsForWorkspace"],
        WORKFLOW_EXECUTIONS_PAGE_SIZE,
        permission=WORKFLOW_EXECUTIONS_PERMISSION,
    )


def _upsert_workflow_executions(nodes: list[dict[str, Any]]) -> None:
    for node in nodes:
        op.upsert(WORKFLOW_EXECUTIONS.name, workflow_execution_row(node))
    log.info(f"{WORKFLOW_EXECUTIONS.name}: {len(nodes)} rows updated")


REQUIRED_PERMISSIONS = {
    "thread:read": "threads",
    "customer:read": "customers",
    "account:read": "accounts",
    "user:read": "users",
    "machineUser:read": "machine user assignees",
    "label:read": "thread labels",
    "labelType:read": "label types",
    "tier:read": "tiers",
    "customerSurvey:read": "survey responses",
    "timeline:read": "thread events",
    "workflowRule:read": "workflow executions",
}


def configuration_form() -> ConfigurationForm:
    form = ConfigurationForm()
    form.add_field(
        form_field.TextField(
            "api_key",
            "API key",
            form_field.TextField.password,
            required=True,
            description="The key of a Plain machine user, starting plainApiKey_",
        )
    )
    form.add_field(
        form_field.DropdownField(
            "region",
            "Region",
            fields=[form_field.DropdownFieldParam(value=r) for r in REGION_API_URLS],
            description="Where the Plain workspace is hosted. Defaults to uk.",
        )
    )
    form.add_field(
        form_field.TextField(
            "sync_from",
            "Sync threads created from",
            description="Optional. Skips threads created before this date.",
            placeholder="2026-01-31",
        )
    )
    form.add_field(
        form_field.ToggleField(
            "include_message_bodies",
            "Sync message bodies",
            description=(
                "Defaults to on. Off keeps messages in thread_events with "
                "their text empty."
            ),
        )
    )
    form.add_field(
        form_field.ToggleField(
            "include_internal_notes",
            "Sync internal notes",
            description="Defaults to off. Needs note:read.",
        )
    )
    form.add_field(
        form_field.ToggleField(
            "include_discussions",
            "Sync discussions",
            description=(
                "Defaults to off. Needs threadDiscussion:read and "
                "threadDiscussionMessage:read."
            ),
        )
    )
    form.add_test(label="Check the API key", func=api_key_works)
    form.add_test(label="Check the API key permissions", func=permissions_present)
    form.add_test(
        label="Check the API key can read deleted threads and customers",
        func=deletions_readable,
    )
    form.add_test(
        label="Check the API key can read the content chosen to sync",
        func=content_readable,
    )
    return form


def api_key_works(configuration: dict[str, str]) -> "TestResponse":
    return _outcome(configuration, _check_api_key)


def permissions_present(configuration: dict[str, str]) -> "TestResponse":
    return _outcome(configuration, _check_permissions)


def deletions_readable(configuration: dict[str, str]) -> "TestResponse":
    return _outcome(configuration, _check_deletions)


def content_readable(configuration: dict[str, str]) -> "TestResponse":
    return _outcome(configuration, _check_content)


def _outcome(
    configuration: dict[str, str], check: Callable[[Client, Config], str | None]
) -> "TestResponse":
    test = Test()
    try:
        config = Config.from_configuration(configuration)
        failure = check(Client(config), config)
    except (ConfigError, PlainApiError) as error:
        return test.failure(str(error))
    return test.success() if failure is None else test.failure(failure)


def _check_api_key(client: Client, config: Config) -> None:
    client.workspace_id()


def _check_deletions(client: Client, config: Config) -> None:
    for feed in deleted_feeds():
        check_readable(client, feed)


def _check_content(client: Client, config: Config) -> str | None:
    # Fails only this test: a sync with these permissions missing still runs, and
    # leaves the content out with a warning.
    if not any(content.enabled(config) for content in OPTIONAL_CONTENT):
        return None
    unreadable = unreadable_content(config, granted_permissions(client))
    if not unreadable:
        return None
    return " ".join(
        [
            *(skipped_message(content, missing) for content, missing in unreadable),
            "Syncs still run without it.",
        ]
    )


def _check_permissions(client: Client, config: Config) -> str | None:
    granted = granted_permissions(client)
    missing = [
        f"{permission} (needed to sync {REQUIRED_PERMISSIONS[permission]})"
        for permission in sorted(REQUIRED_PERMISSIONS)
        if permission not in granted
    ]
    if not missing:
        return None
    many = len(missing) > 1
    return (
        f"The API key is missing {len(missing)} permission{'s' if many else ''}: "
        f"{', '.join(missing)}. Use an API key that grants "
        f"{'them' if many else 'it'}, then run Save & Test again."
    )


def schema(configuration: dict[str, str]) -> list[dict[str, object]]:
    return fivetran_schema()


def update(configuration: dict[str, str], state: dict[str, object]) -> None:
    config = Config.from_configuration(configuration)
    # Before any request, so a state this connector cannot read stops the sync early.
    stored = State.load(state) if state else None
    client = Client(config)
    workspace_id = client.workspace_id()
    if stored is not None and stored.workspace_id != workspace_id:
        raise StateError(
            "This API key belongs to a different Plain workspace. Restore a key "
            "for the original workspace, or create a separate Fivetran connection."
        )
    sync_state = stored if stored is not None else State(workspace_id)
    log.info(f"Connected to Plain workspace {workspace_id}")
    config = readable_content(client, config)

    save = Checkpointer(lambda: op.checkpoint(state=sync_state.dump(__version__)))

    if stored is None:
        save()
    sync_users(client)
    specs = tables(config)
    run_historical_sync(client, sync_state, specs, save, now=datetime.now(UTC))
    # A fresh time: the historical sync can run for hours.
    run_updated_windows(client, sync_state, specs, save, now=datetime.now(UTC))
    sync_workflow_executions(client, sync_state, save, now=datetime.now(UTC))
    # After the updates, so a row read earlier in this sync is deleted last.
    sync_deleted_accounts(client, save)
    run_delete_windows(client, sync_state, deleted_feeds(), save, now=datetime.now(UTC))
    save()


connector = Connector(
    update=update, schema=schema, configuration_form=configuration_form
)

if __name__ == "__main__":
    # `fivetran configuration` encrypts the api_key and only the CLI decrypts it.
    # SDK internal, so imported here rather than in the deployed connector.
    from fivetran_connector_sdk_cli.configuration_decryption import (
        decrypt_configuration_values,
    )

    with open("configuration.json") as f:
        connector.debug(configuration=decrypt_configuration_values(json.load(f)))
