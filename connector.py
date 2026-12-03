import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta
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
    State,
    StateError,
    Table,
    TableSpec,
    check_readable,
    datetime_filter,
    format_time,
    run_delete_windows,
    run_historical_sync,
    run_updated_windows,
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

TABLES = (THREADS, CUSTOMERS, ACCOUNTS, USERS)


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
    """Name the union member as the enum value it stands for, e.g. IMMINENT_BREACH."""
    if detail is None:
        return None
    name = detail["__typename"].removeprefix(SLA_TYPE_PREFIX)
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).upper()


def user_row(node: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": node["id"],
        "email": node["email"],
        "created_at": node["createdAt"]["iso8601"],
        "updated_at": node["updatedAt"]["iso8601"],
    }


THREADS_PAGE_SIZE = 50
THREADS_PERMISSION = "thread:read"
# Answering a survey does not move a thread's `updatedAt`, so this window selects
# threads by when their survey was answered.
THREADS_CSAT = "threads_csat"
# `threads` cannot sort by `updatedAt`, so every read pages by creation time, which
# never changes, and the windows only select rows.
SORT_BY = {"field": "CREATED_AT", "direction": "ASC"}


def threads_spec(config: Config) -> TableSpec:
    return TableSpec(
        table=THREADS,
        query=queries.THREADS,
        to_row=thread_row,
        permission=THREADS_PERMISSION,
        page_size=THREADS_PAGE_SIZE,
        windows=(THREADS.name, THREADS_CSAT, DELETED_THREADS),
        window_filters={THREADS_CSAT: _answered_between},
        sort_by=SORT_BY,
        filters=_created_filter(config) or None,
    )


def _answered_between(start: datetime, end: datetime) -> dict[str, Any]:
    return {"surveyResponse": {"responseAt": datetime_filter(start, end)}}


def _created_filter(config: Config) -> dict[str, Any]:
    if config.sync_from is None:
        return {}
    start = datetime.combine(config.sync_from, time.min, UTC)
    return {"createdAt": {"after": format_time(start)}}


CUSTOMER_RECONCILIATION_INTERVAL = timedelta(days=7)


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
    form.add_test(label="Check the API key", func=api_key_works)
    form.add_test(label="Check the API key permissions", func=permissions_present)
    form.add_test(
        label="Check the API key can read deleted threads and customers",
        func=deletions_readable,
    )
    return form


def api_key_works(configuration: dict[str, str]) -> "TestResponse":
    return _outcome(configuration, _check_api_key)


def permissions_present(configuration: dict[str, str]) -> "TestResponse":
    return _outcome(configuration, _check_permissions)


def deletions_readable(configuration: dict[str, str]) -> "TestResponse":
    return _outcome(configuration, _check_deletions)


def _outcome(
    configuration: dict[str, str], check: Callable[[Client], str | None]
) -> "TestResponse":
    test = Test()
    try:
        failure = check(Client(Config.from_configuration(configuration)))
    except (ConfigError, PlainApiError) as error:
        return test.failure(str(error))
    return test.success() if failure is None else test.failure(failure)


def _check_api_key(client: Client) -> None:
    client.workspace_id()


def _check_deletions(client: Client) -> None:
    for feed in deleted_feeds():
        check_readable(client, feed)


def _check_permissions(client: Client) -> str | None:
    data = client.execute(queries.MY_PERMISSIONS)
    granted = set(data["myPermissions"]["permissions"])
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

    save = Checkpointer(lambda: op.checkpoint(state=sync_state.dump(__version__)))

    if stored is None:
        save()
    sync_users(client)
    specs = tables(config)
    run_historical_sync(client, sync_state, specs, save, now=datetime.now(UTC))
    # A fresh time: the historical sync can run for hours.
    run_updated_windows(client, sync_state, specs, save, now=datetime.now(UTC))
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
