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
