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

The first sync reads every in-scope thread’s timeline and can take hours. Later syncs read the newest 50 eligible entries on changed threads and page back to the start of the sync window. Edits on quiet threads and older backdated events can be missed. Label names refresh when the thread is read again.

Customers are checked in full weekly, accounts daily, and users on every sync. Thread and customer deletions are tracked from the first sync, subject to Plain’s deletion history. To exclude a deleted parent’s children, join to the parent and filter on `_fivetran_deleted = false`. Individually deleted timeline entries keep their rows. [Full schema](connector.py)

## Setup

### Permissions

In Plain, open **Settings → Machine users & agents**, add an **API User**, and create a key with these read permissions. Copy the key when Plain displays it.

| Data | Required permissions |
| --- | --- |
| Threads and timelines | `thread:read`, `timeline:read`, `customerSurvey:read` |
| Customers, accounts and tiers | `customer:read`, `account:read`, `tier:read` |
| Assignees and labels | `user:read`, `machineUser:read`, `label:read`, `labelType:read` |
| Workflow runs | `workflowRule:read` |

Grant `customer:read` for every customer and `timeline:read` for every thread the key can read.

For an IP-restricted key, allow the addresses under **Edit connection → IPs / Host Names** in Fivetran. Hybrid deployments use the agent’s outbound IP, and local tests use yours. [Fivetran IP addresses](https://fivetran.com/docs/security-and-privacy/ips)

To rotate the key, create another on the same machine user with the same permissions and IP allowlist. Update it in Fivetran, run **Save & Test**, and revoke the old key after a successful sync. Revoke an exposed key immediately.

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
| `include_message_bodies` | `true` | Include message text. Turning this off does not erase message text already synced to your warehouse. |
| `include_internal_notes` | `false` | Include note text. Requires `note:read`. |
| `include_discussions` | `false` | Include discussions. Requires `threadDiscussion:read` and `threadDiscussionMessage:read`. |

With message bodies off, email subjects and visible recipients, attachment IDs, custom entry titles, and thread and customer event content remain. Internal notes keep their text when enabled. Attachment files and BCC recipients are excluded.

Missing note or discussion permissions fail the corresponding setup check. A running sync warns and skips that content. Enabling it or restoring permission applies to future reads without a historical backfill. [Example configuration](configuration.example.json)

## Local development

Run `python .github/tests/smoke.py` for a credential-free test with a temporary DuckDB warehouse. To debug against your workspace, run `python connector.py` with your local `configuration.json`. The SDK writes to `files/warehouse.db`.

[Report a security issue](SECURITY.md)
