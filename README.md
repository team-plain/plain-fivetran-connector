---
name: Plain
description: Sync threads, thread events and labels, customers, accounts, workflow executions and users from a Plain workspace
category: SaaS & APIs
---

# Plain Fivetran connector

Sync a Plain workspace to your warehouse using the [Fivetran Connector SDK](https://fivetran.com/docs/connector-sdk). You deploy the connector to your Fivetran account and give it read access to Plain. This release supports UK workspaces.

## What it syncs

| Table | Each row represents |
| --- | --- |
| `threads` | A thread, with its customer, account, assignee, status, SLA and CSAT |
| `thread_events` | A timeline entry, with its actor, timestamp, type and JSON payload |
| `thread_labels` | A label on a thread, keyed by thread ID and label type ID |
| `customers` | A customer, with email, external ID and spam status |
| `accounts` | An account, with name, domain, external ID and tier |
| `workflow_executions` | A finished workflow run, with status, duration and associated entity |
| `users` | A workspace user and their email |

The first sync reads the full timeline of each in-scope thread and can take hours. Later syncs revisit changed threads. Edits on quiet threads and older backdated events can be missed. See [sync behavior and deletions](docs/operations.md#sync-behavior) and the [full schema](connector.py).

## Setup

### Permissions

In Plain, open **Settings → Machine users & agents**, add an **API User**, and create a key with these read permissions. Copy the key when Plain displays it.

| Data | Required permissions |
| --- | --- |
| Threads and timelines | `thread:read`, `timeline:read`, `customerSurvey:read` |
| Customers, accounts and tiers | `customer:read`, `account:read`, `tier:read` |
| Assignees and labels | `user:read`, `machineUser:read`, `label:read`, `labelType:read` |
| Workflow runs | `workflowRule:read` |

Grant `customer:read` for every customer and `timeline:read` for every thread the key can read. For an IP-restricted key, [allow the connection’s outbound addresses](docs/operations.md#ip-allowlist).

### Before upgrading from 1.x

**The first 2.0 sync backfills historical conversations with message bodies on by default.** Pause the connection and add `timeline:read` and `workflowRule:read` before deploying. To exclude historical message text, turn off **Sync message bodies** in **Edit connection** after deploying and before resuming. With the CLI, set `include_message_bodies` to `false` using `fivetran configuration` and pass the resulting configuration when you redeploy. Use the existing connection name and run **Save & Test** before resuming. [Release notes](CHANGELOG.md)

### Deploy to Fivetran

From a checkout of the release tag, install the tested SDK and create your configuration. You need [uv](https://docs.astral.sh/uv/) and a Fivetran destination.

```sh
uv venv --python 3.14
source .venv/bin/activate
uv pip install fivetran-connector-sdk==3.1.3
fivetran configuration
```

Enter your Plain key when prompted. The CLI writes `configuration.json` with the key encrypted. Set `FIVETRAN_API_KEY` to your base64-encoded Fivetran `key:secret` pair. [Fivetran API credentials](https://fivetran.com/docs/developer-resources/rest-api/getting-started)

```sh
fivetran deploy --destination "YOUR_DESTINATION" --connection plain_uk \
  --python 3.14 --configuration configuration.json
```

Open the connection from the CLI link, run **Save & Test**, then start the sync. The connection name becomes the destination schema, for example `plain_uk.threads`. On redeploy, pass `--python` again and omit `--configuration` to keep the stored settings.

## Configuration

| Setting | Default | Effect |
| --- | --- | --- |
| `api_key` | Required | Plain machine-user key |
| `region` | `uk` | Plain workspace region |
| `sync_from` | All dates | Earliest thread creation date, inclusive at midnight UTC. Set before the first sync. |
| `include_message_bodies` | `true` | Include message text. Email subjects and visible recipients remain when off. |
| `include_internal_notes` | `false` | Include note text. Requires `note:read`. |
| `include_discussions` | `false` | Include discussions. Requires `threadDiscussion:read` and `threadDiscussionMessage:read`. |

An enabled option with missing note or discussion permissions fails its setup check. A running sync warns and skips that content. Changing a setting applies to future reads. Attachment files and BCC recipients are excluded. [Fields retained by each setting](docs/operations.md#thread-event-content) · [Example configuration](configuration.example.json)

### Removing previously synced content

Turning a setting off leaves previously delivered content in the warehouse. Follow the [cleanup procedure and Snowflake verification query](docs/operations.md#removing-previously-synced-content) to remove it.

## Local development

Run `python .github/tests/smoke.py` for a credential-free test with a temporary DuckDB warehouse. To debug against your workspace, run `python connector.py` with your local `configuration.json`. The SDK writes to `files/warehouse.db`.

[Key rotation](docs/operations.md#key-rotation) · [Report a security issue](SECURITY.md)
