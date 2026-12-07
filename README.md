---
name: Plain
description: Sync threads, thread events and labels, customers, accounts, workflow executions and users from a Plain workspace
category: SaaS & APIs
---

# plain-fivetran-connector

A [Fivetran Connector SDK](https://fivetran.com/docs/connector-sdk) connector that syncs a Plain workspace into your warehouse through Plain's GraphQL API. You deploy it into your own Fivetran account, and it reads from Plain with an API key you create.

## What It Syncs

| Table                 | One row per                                                                                                           |
| --------------------- | --------------------------------------------------------------------------------------------------------------------- |
| `threads`             | Thread: status, priority, channel, customer, account, tier, assignee, message times, SLA status, CSAT answer and label types |
| `thread_events`       | Entry on a thread's timeline: thread, customer, time, entry type, actor, and the entry's own fields as JSON in `entry` |
| `thread_labels`       | Label on a thread: thread, label type and its name, label ID, when it was added                                       |
| `customers`           | Customer: ID, external ID, email, spam flag                                                                           |
| `accounts`            | Account: ID, external ID, name, primary domain, tier                                                                  |
| `workflow_executions` | Finished workflow run: workflow, trigger, status, error message, start and finish times, duration, entity, manual trigger |
| `users`               | Workspace user: ID, email                                                                                             |

Every table's primary key is `id`, except `thread_labels`, whose key is `thread_id` and `label_type_id`. `threads`, `customers`, `accounts` and `users` also have `created_at` and `updated_at`; a thread event has `occurred_at`, a thread label `added_at`, and a workflow run `started_at` and `completed_at`. Tier and label type columns hold IDs only; `thread_labels` also has `label_type_name`. `connector.py` lists every column and type.

- The first sync reads every active account, customer and in-scope thread. Later syncs read the rows whose `updated_at` moved, starting a few minutes early so late arriving rows are not missed, and upsert them on their primary key. Customers are also read in full once a week, so customers imported with an old `updated_at` are picked up. `users` is read in full on every sync, and a user marked deleted or missing from the latest read is soft deleted (`_fivetran_deleted` is true).
- Whenever a thread is read, its timeline entries are upserted into `thread_events` on the entry ID. The first sync reads each thread's whole timeline, which makes it slower: each 50 entries beyond a thread's first 50 cost one more request, so a large workspace can take hours. Each further page is written before the next is read, so a long timeline does not grow the connector's memory. Later syncs read every entry a changed thread gained since the previous sync. `entry_type` is the entry's type as Plain's API names it, such as `EMAIL` or `THREAD_STATUS_TRANSITIONED`, and `entry` holds that type's fields under their API names. An entry type Plain adds later is synced once a release of the connector lists it. Internal notes and discussions are left out unless you turn them on, and message text can be left out too; see [Thread Event Content](#thread-event-content).
- Whenever a thread is read, its labels are upserted into `thread_labels`, so its rows match the thread's `label_type_ids`. A label removed in Plain is soft deleted when the thread is next read, found through the thread's label change entries. `label_type_name` is the name when the thread was last read, so renaming a label type in Plain updates a thread's rows only when that thread next changes.
- Some entries do not change a thread's `updated_at`, so they arrive the next time the thread changes for another reason, as long as they are among its 50 newest entries or were added since the previous sync:
  - internal notes, thread events, customer events and survey requests (a survey request also arrives when the survey is answered)
  - edits to existing entries, such as an edited message or an email's delivery status
  - messages timed before the thread's latest message, such as imported or late delivered messages
  - merged thread messages, linked issue status changes, and emails that are not part of the conversation (such as survey emails), unless they change the thread's status or preview
- `workflow_executions` holds runs that have finished: succeeded, failed or cancelled. A run arrives once, with its final status, on the first sync after it finishes, so queued, running and waiting runs are not in the table. Runs sync by `completed_at` with a short overlap, and the first sync reads every finished run. `entity_type` and `entity_id` name the thread a run was for, or the workspace for a scheduled workflow. Step results and credits are not synced.
- Threads and customers deleted in Plain are soft deleted on a later sync, using Plain's lists of deletions. Only deletions after your first sync are found, and for threads only those after the workspace's deletion audit log was enabled. Rows that refer to a deleted row are not marked, so to leave out a deleted customer's threads, join `threads` to `customers` and filter on `_fivetran_deleted`. Likewise, join `thread_events` and `thread_labels` to `threads` to leave out a deleted thread's entries and labels. An entry deleted in Plain keeps its row.
- Each sync reads the IDs of deleted accounts and soft deletes matching warehouse rows. This also repairs previously synced accounts. Plain can erase a deleted account before it appears in that list, so once a day a sync also reads every active account and, when the sync succeeds, soft deletes each account row it did not read. An erased account is soft deleted within a day plus your sync frequency. A reconciliation that fails partway deletes nothing, and the next sync runs it again.
- The connector only reads from Plain. It caps requests at 250 per minute, paces calls using Plain’s remaining quota and reset time, and gradually recovers after a 429.

## Setup

### Create a Machine User and API Key

In Plain, go to Settings → Machine users & agents, add a machine user of type API User, and add an API key with the permissions below. Copy the key when Plain shows it, because you can't see it again. Plain's [authentication docs](https://www.plain.com/docs/graphql/authentication) have more detail.

### Permissions

The key needs these read permissions. The connector never writes to Plain.

| Permission            | Needed for                                |
| --------------------- | ----------------------------------------- |
| `thread:read`         | Threads and deleted threads               |
| `customer:read`       | Customers and deleted customers           |
| `account:read`        | Accounts                                  |
| `user:read`           | Users                                     |
| `machineUser:read`    | Machine users assigned to threads         |
| `label:read`          | Thread labels                             |
| `labelType:read`      | Label type IDs on threads and names in `thread_labels` |
| `tier:read`           | Tiers, as the IDs on threads and accounts |
| `customerSurvey:read` | Survey responses, as the CSAT columns     |
| `timeline:read`       | Thread events                             |
| `workflowRule:read`   | Workflow executions                       |

`customer:read` must apply to every customer. Plain lists deleted customers only to a key that can read all of them, and a key limited to some customers fails the sync with an error that says so. Likewise, `timeline:read` must apply to every thread the key can read. Without `timeline:read` or `workflowRule:read`, every sync fails.

Two optional settings need more: `include_internal_notes` needs `note:read`, and `include_discussions` needs `threadDiscussion:read` and `threadDiscussionMessage:read`. See [Thread Event Content](#thread-event-content).

Save & Test checks that the key works, has all of these and can read the lists of deleted threads and customers, and it names anything missing. A fourth check covers the optional settings: when one is on and the key lacks its permissions, only that check fails, because syncs still run and leave that content out.

Save & Test and a sync report a missing permission in different places. Save & Test's "Check the API key permissions" step names each missing permission with the table it is needed for, for example `timeline:read (needed to sync thread events)`. A sync reports on the connection's dashboard: without `timeline:read` it fails, because it cannot read thread timelines, and without `workflowRule:read` it fails, because it cannot read workflow runs.

### Before Upgrading From 1.x

A 1.x configuration has no `include_message_bodies`, so it is on, and the first 2.0 sync reads every thread's whole timeline again, message text included, into `thread_events`. Anyone who can query that table can then read those conversations. Email subjects, senders and visible recipients are synced even with message text off.

To keep message text out of your warehouse, set `include_message_bodies` to `false` before the first 2.0 sync, in one of two ways:

- In the setup form: pause the connection in Fivetran, then deploy 2.0 as below. Open the connection, choose Edit connection, turn off Sync message bodies and run Save & Test. Resume the connection once it passes.
- With the CLI: run `fivetran configuration` and answer `false` for `include_message_bodies`. It prompts for every field, so enter the API key and your other settings again. Then deploy with the same `--connection` name and `--configuration configuration.json`. Leaving `--configuration` out keeps the stored 1.x values, with message text on.

Turning it off after the first 2.0 sync does not remove the text that sync delivered; see [Removing Previously Synced Content](#removing-previously-synced-content).

### Upgrade From 1.x

Do these steps in order, before you run `fivetran deploy` from a checkout of the 2.0 tag. A new connection does not need them.

1. Add `timeline:read` and `workflowRule:read` to the API key's machine user in Plain. Without either, every 2.0 sync fails.
2. Choose whether to sync message text before the first 2.0 sync, as in [Before Upgrading From 1.x](#before-upgrading-from-1x).
3. Run the deploy command in [Deploy to Fivetran](#deploy-to-fivetran). If you set `include_message_bodies` with `fivetran configuration`, pass `--configuration configuration.json`.
4. Run Save & Test. It should pass; see [Permissions](#permissions) for what a failure means.

The first 2.0 sync reads every thread again with its whole timeline, to fill `thread_events` and `thread_labels`, then carries on as before; customers are not read again. It also reads every finished workflow run, and runs the account reconciliation, so account rows Plain has erased are soft deleted without a resync. Expect that sync to take longer, possibly hours on a large workspace.

### Deploy to Fivetran

You need Python 3.11 or later and a Fivetran account with a destination. Clone this repository, check out a release tag (the notes are in [CHANGELOG.md](CHANGELOG.md)) and install the Connector SDK, which provides the `fivetran` command, into a virtualenv with [uv](https://docs.astral.sh/uv/). Version 3.1.3 is the one this release was tested with:

```shell
uv venv --python 3.14
source .venv/bin/activate
uv pip install fivetran-connector-sdk==3.1.3
```

Then, from the root of the checkout:

1. Create the connection configuration:

   ```shell
   fivetran configuration
   ```

   It prompts for the setup form fields and writes `configuration.json`, which is gitignored. The API key is stored encrypted, so don't edit it by hand. `fivetran configuration --test` runs the Save & Test checks before you deploy.

2. Create a Fivetran API key, following Fivetran's [REST API guide](https://fivetran.com/docs/developer-resources/rest-api/getting-started). Base64 encode it as `key:secret` and put it in the `FIVETRAN_API_KEY` environment variable. Never commit it.

3. Deploy:

   ```shell
   fivetran deploy \
     --destination <your destination name> \
     --connection plain_uk \
     --python 3.14 \
     --configuration configuration.json
   ```

   - `--destination` is the name shown on the Destinations page in Fivetran.
   - `--connection` starts with a lowercase letter or an underscore and holds only lowercase letters, numbers and underscores. It names the schema, so `plain_uk` gives `plain_uk.threads`.
   - `--python` is the connector's Python version, 3.11 or later. Pass it on every deploy: a redeploy does not carry the version over, and without the flag Fivetran uses `python_version` in `pyproject.toml` (3.14).
   - `--configuration` is the file from step 1. On a redeploy, leave it out to keep the stored values.

4. The new connection is paused. Open it in Fivetran (the CLI prints a link), run Save & Test, then start the initial sync. Alternatively, add `--start-sync` to the deploy command.

To upgrade, read the release notes (for 2.0, follow [Upgrade From 1.x](#upgrade-from-1x) first), then run `fivetran deploy` again with the same connection name from a checkout of the new tag. Pass `--python` again, and `--yes` to skip the overwrite prompt. Fivetran's [deployment docs](https://fivetran.com/docs/connector-sdk/deploying-connectors) cover CI/CD and the other options.

## Configuration

| Key                      | Required | Value                                                                                           |
| ------------------------ | -------- | ----------------------------------------------------------------------------------------------- |
| `api_key`                | Yes      | A Plain API key (`plainApiKey_…`) with the [permissions](#permissions) above.                   |
| `region`                 | No       | The region of the workspace. `uk` is the only supported value.                                  |
| `sync_from`              | No       | An ISO date such as `2026-01-31`. Threads created before midnight UTC on this date are skipped. |
| `include_message_bodies` | No       | `true` (default) or `false`. See [Thread Event Content](#thread-event-content).                 |
| `include_internal_notes` | No       | `true` or `false` (default). See [Thread Event Content](#thread-event-content).                 |
| `include_discussions`    | No       | `true` or `false` (default). See [Thread Event Content](#thread-event-content).                 |

`sync_from` only filters threads, and with them their events and labels. Set it before the first sync: changing it later does not read the threads it skipped. `configuration.example.json` shows the shape.

### Thread Event Content

Three settings decide how much of each conversation lands in `thread_events`. They are toggles in the setup form.

| Key                      | Default | When off                                                                                                                                                                                                                                                                                                                                                   |
| ------------------------ | ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `include_message_bodies` | On      | Messages are still synced, with their text empty: `text` on chats, Slack and Microsoft Teams messages and discussion messages, `textContent` on emails, `markdownContent` on Discord messages, `markdown` on help center AI conversation messages, and `components` on custom entries. Email subjects, senders and visible recipients, custom entry titles and attachment IDs are kept, and so is the text of internal notes and of thread and customer events. |
| `include_internal_notes` | Off     | `NOTE` entries are not synced. On needs `note:read`.                                                                                                                                                                                                                                                                                                       |
| `include_discussions`    | Off     | `THREAD_DISCUSSION`, `THREAD_DISCUSSION_MESSAGE` and `THREAD_DISCUSSION_RESOLVED` entries are not synced. On needs `threadDiscussion:read` and `threadDiscussionMessage:read`.                                                                                                                                                                             |

The connector checks these permissions itself before it asks Plain for notes or discussions, so a key whose admin left them out never syncs that content. If a setting is on and the key lacks its permissions, Save & Test's content check fails, and each sync leaves that content out, with a warning in the Fivetran dashboard, until you grant the permissions or turn the setting off.

A change applies to entries read from then on. It does not read history again: turning a setting on fills in older entries only when their thread is read again, and turning one off leaves what was already synced in place until you remove it in your warehouse (message text is cleared only on entries read again). See [Removing Previously Synced Content](#removing-previously-synced-content).

Attachment files are never downloaded; `entry` holds attachment IDs only. On an email, `entry` holds the sender in `from` and the visible recipients in `to` and `additionalRecipients`. BCC recipients are never synced. Even with the defaults, `thread_events` holds what customers wrote to you, so limit who can query it.

### Removing Previously Synced Content

Turning a setting off, redeploying, or a soft delete does not erase values already in your warehouse. A setting applies only to entries read from then on, and an entry is read again only when its thread changes and the entry is among those that read covers. A redeploy rewrites no rows. A soft delete sets `_fivetran_deleted` and keeps every other value. Cleanup is up to you, in your destination.

For example, to stop syncing message text and remove what was already synced:

1. Pause the connection in Fivetran, so no sync writes while you clean up.
2. Turn off `include_message_bodies`, in the setup form or with `fivetran configuration` and a redeploy with `--configuration`.
3. Find the affected `thread_events` rows:
   - Message text from before the change: rows whose `entry_type` is a message type in the table above and whose body field is not null. Set those body fields to null, as the connector writes them with the setting off.
   - An entry deleted in Plain, or one on a thread deleted in Plain: the connector never reads it again, so its row keeps every value whatever the settings. Find it by its `id`, or join to `threads` on `thread_id` and filter on `_fivetran_deleted`, then delete the row or clear its fields. A row deleted while its entry still exists in Plain comes back, under the current settings, the next time its thread is read.
4. Clean those fields or rows in the destination with your warehouse's own statements, under your own change controls.
5. Verify. This read only Snowflake query lists rows that still hold message text, so it returns nothing once step 4 is done (replace `plain_uk` with your connection's schema, and add `or id = '<entry ID>'` to check a row you deleted):

   ```sql
   select id, thread_id, entry_type
   from plain_uk.thread_events
   where coalesce(not is_null_value(
           case entry_type
             when 'EMAIL' then entry:textContent
             when 'DISCORD_MESSAGE' then entry:markdownContent
             when 'HELP_CENTER_AI_CONVERSATION_MESSAGE' then entry:markdown
             when 'CUSTOM' then entry:components
             when 'CHAT' then entry:text
             when 'SLACK_MESSAGE' then entry:text
             when 'SLACK_REPLY' then entry:text
             when 'MS_TEAMS_MESSAGE' then entry:text
             when 'THREAD_DISCUSSION_MESSAGE' then entry:text
           end), false);
   ```

6. Resume the connection.

This cleans only the table the connector writes. Copies made from it, such as transformation models, BI extracts and exports, and your warehouse's own time travel, snapshots and backups, keep their values under their own retention settings, so clean or expire those separately.

## IP Allowlist

Optional. If you restrict the API key to IP ranges in Plain, add Fivetran's addresses or syncs fail with a 403. Read them in Fivetran under the connection's Edit connection → IPs / Host Names; they depend on your destination's cloud provider and region and can change (see Fivetran's [IP address list](https://fivetran.com/docs/security-and-privacy/ips)). With Hybrid Deployment, allow your own environment's outbound addresses instead.

If a request fails with a 403, find where it ran before you change the allowlist. A local test, such as `fivetran configuration --test` or `python connector.py`, comes from your network's outbound address. Save & Test and syncs of a Fivetran hosted connection come from the Fivetran addresses above, and with Hybrid Deployment from your agent's. Allow only that address or range. If it is already allowed, check the key's permissions: a 403 alone does not say which check failed.

## Key Rotation

A machine user can hold more than one API key, so you can rotate without downtime. Add a new key to the same machine user in Plain, with the same permissions and IP allowlist. In Fivetran, paste it into the connection (Settings → Edit connection → API key) and run Save & Test, or run `fivetran configuration` and redeploy with `--configuration`. Once a sync has succeeded, delete the old key in Plain. If a key has been exposed, delete it straight away; syncs fail until the new key is in place.

## Local Development

Use a virtualenv with Python 3.11 or later and the Connector SDK installed as described in [Deploy to Fivetran](#deploy-to-fivetran). To sync a real workspace locally, put your configuration in `configuration.json` (gitignored, since it holds the API key) and run `python connector.py`. This is a debug run: it writes the rows to a local DuckDB file, `files/warehouse.db` (gitignored), and sends nothing to Fivetran or your warehouse.

With the same virtualenv active, run `python .github/tests/smoke.py` to exercise the connector without credentials. It runs an initial sync and a follow-up sync against a synthetic workspace, then checks the account and user deletion flags in a temporary DuckDB warehouse.

## Security

To report a vulnerability, follow [SECURITY.md](SECURITY.md). Don't open a public issue.
