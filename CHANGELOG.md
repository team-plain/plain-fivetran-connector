# Changelog

All notable changes to this connector are listed here, newest first. Each release is tagged `vX.Y.Z` and published under Releases with the same notes.

To upgrade, deploy the new release with `fivetran deploy`. Nothing updates automatically; a deployed connection keeps running the version you last deployed.

## Versioning

This project uses [Semantic Versioning](https://semver.org). For a data connector that means:

- **Major** (2.0.0): a change that can break your warehouse or your setup. Removing or renaming a table or column, changing a column type or primary key, or requiring new configuration values. The notes for a major release say what to do before upgrading.
- **Minor** (1.1.0): a backward compatible addition, such as a new table, a new column or an optional setting.
- **Patch** (1.0.1): a bug or security fix with no schema change.

Every release lists any schema changes and any action you need to take. Each checkpoint records its state-format version and the connector release that wrote it. A connector can resume from a newer release when it supports that format. An unsupported newer format stops the sync before any writes.

## [Unreleased]

## [2.0.1] - 2026-12-07

Documentation only. Existing connections do not need to redeploy.

The [README](README.md) now focuses on setup and upgrades. The [operations guide](docs/operations.md) covers sync behavior, data cleanup, IP allowlisting and key rotation.

## [2.0.0] - 2026-12-07

Adds thread timelines, thread labels and workflow runs. This is a major release because the API key needs two new permissions, `timeline:read` and `workflowRule:read`, and without either every sync fails.

### Before You Upgrade

1. Add these permissions to the Plain API key the connection uses, before you deploy 2.0.0:
   - `timeline:read`, required. Without it every sync fails. It must apply to every thread the key can read.
   - `workflowRule:read`, required. Without it every sync fails.
   - Only if you turn the settings on: `note:read` for `include_internal_notes`, and `threadDiscussion:read` and `threadDiscussionMessage:read` for `include_discussions`.
2. Decide whether message text belongs in your warehouse. A 1.x configuration has no `include_message_bodies`, so it is on, and the first 2.0.0 sync writes the text of every message into `thread_events`. To keep it out, turn the setting off before that sync; the README's "Before Upgrading From 1.x" section shows how. Turning it off later does not remove text already synced.
3. Deploy 2.0.0 with `fivetran deploy`, as described in the README, then run Save & Test.
4. Expect a longer sync after the upgrade. The first 2.0.0 sync reads every thread again with its whole timeline, to fill `thread_events` and `thread_labels`, then carries on as before. Each 50 timeline entries beyond a thread's first 50 cost one more request, so a large workspace can take hours. `customers` is not read again. The same sync also reads every finished workflow run and every active account.

No existing table, column or primary key changes, and no resync is needed.

### Added

- `thread_events`: one row per entry on a thread's timeline, with the thread, customer, time, entry type, actor, and the entry's own fields as JSON in `entry`. Entries are read whenever their thread is read; later syncs read every entry a changed thread gained since the previous sync.
- `thread_labels`: one row per label on a thread, keyed on `thread_id` and `label_type_id`, with the label type's name in `label_type_name`. A label removed in Plain is soft deleted when the thread is next read.
- `workflow_executions`: one row per finished workflow run, synced by `completed_at`. Queued, running and waiting runs are not synced.
- Three settings that decide what `thread_events` holds:
  - `include_message_bodies`, on by default. Off keeps messages with their text empty.
  - `include_internal_notes`, off by default. On needs `note:read`.
  - `include_discussions`, off by default. On needs `threadDiscussion:read` and `threadDiscussionMessage:read`.

  If a setting is on and the key lacks its permissions, the sync leaves that content out with a warning instead of failing.
- A fourth Save & Test check, which fails when a content setting is on and the key lacks its permissions.
- A daily account reconciliation. Plain can erase a deleted account before it lists it as deleted, so once a day a sync reads every active account and, when the sync succeeds, soft deletes each account row it did not read. The first 2.0.0 sync runs it, which also soft deletes accounts erased while 1.x was deployed.

### Changed

- The API key needs `timeline:read` and `workflowRule:read`. Save & Test names them when they are missing.
- A permission error names every permission the failed request needed.

### Known Limitations

- Some timeline entries do not change a thread's `updated_at`, such as internal notes, edits to existing entries and backdated messages. They arrive the next time the thread changes for another reason, as long as they are among its 50 newest entries or were added since the previous sync. The README lists them.
- An entry deleted in Plain keeps its row in `thread_events`. Rows in `thread_events` and `thread_labels` are not marked when their thread is deleted; join them to `threads` and filter on `_fivetran_deleted`.
- Changing a content setting applies to entries read from then on. It does not read history again.
- Attachment files are not downloaded; `entry` holds attachment IDs only. BCC recipients of emails are not synced.
- `label_type_name` is the name when the thread was last read, so renaming a label type updates a thread's rows only when that thread next changes.
- Turning a setting off, redeploying or a soft delete does not erase values already in your warehouse. The README's "Removing Previously Synced Content" section shows how to clean them up.

## [1.0.0] - 2026-12-03

First public release. Thread label IDs are stored as JSON arrays. If you ran a prerelease that stored them as strings, use Fivetran’s "Resync all historical data" after upgrading to rewrite unchanged threads.

### Added

- Four tables: `threads`, `customers`, `accounts` and `users`. Each has a primary key `id` plus `created_at` and `updated_at`.
- Incremental sync. The first sync reads every active account, customer and in-scope thread; later syncs read rows whose `updated_at` moved, starting a few minutes early so late arriving rows are not missed. Customers are also read in full once a week, so customers imported with an old `updated_at` are picked up.
- Customer satisfaction (CSAT) answers on `threads`. Answering a survey does not move a thread's `updated_at`, so threads are also read by when their survey was answered.
- Soft deletes. A thread or customer deleted in Plain is marked with `_fivetran_deleted` on a later sync, found through Plain's lists of deleted threads and customers. Each sync also reads deleted account IDs and marks matching accounts as deleted. A user marked deleted or missing from the latest read is marked the same way.
- A setup form that checks your API key, its permissions, and that it can read the lists of deleted threads and customers before the first sync.
- Support for Plain's UK region.
- Request pacing capped at 250 requests per minute, with support for Plain’s quota and reset headers and gradual recovery after throttling.
- Versioned sync state, with a guard against unsupported newer state formats.
- A workspace check before writing, so rotating an API key cannot mix data from different workspaces.

### Known Limitations

- Deleted threads are found only from the time the workspace's deletion audit log was enabled, and the connector starts reading deletions at your first sync, so earlier deletions are not detected.
- Rows that refer to a deleted thread or customer are not marked. To leave out a deleted customer's threads, join `threads` to `customers` and filter on `_fivetran_deleted`.
- Tier and label type columns hold IDs only, because those objects are not synced.
