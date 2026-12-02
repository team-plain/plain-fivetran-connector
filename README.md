---
name: Plain
description: Sync threads, customers, accounts and users from a Plain workspace
category: SaaS & APIs
---

# plain-fivetran-connector

A [Fivetran Connector SDK](https://fivetran.com/docs/connector-sdk) connector that syncs a Plain workspace into your warehouse through Plain's GraphQL API. You deploy it into your own Fivetran account, and it reads from Plain with an API key you create.

## What It Syncs

| Table       | One row per                                                                                                                       |
| ----------- | --------------------------------------------------------------------------------------------------------------------------------- |
| `threads`   | Thread: status, priority, channel, customer, account, tier, assignee, message times, SLA status, CSAT answer and label types |
| `customers` | Customer: ID, external ID, email, spam flag                                                                                       |
| `accounts`  | Account: ID, external ID, name, primary domain, tier                                                                              |
| `users`     | Workspace user: ID, email                                                                                                         |

Every table also has `created_at` and `updated_at`, and its primary key is `id`. Tier and label type columns hold IDs only. `connector.py` lists every column and type.

- The first sync reads every active account, customer and in-scope thread. Later syncs read the rows whose `updated_at` moved, starting a few minutes early so late arriving rows are not missed, and upsert them on their primary key. Customers are also read in full once a week, so customers imported with an old `updated_at` are picked up. `users` is read in full on every sync, and a user marked deleted or missing from the latest read is soft deleted (`_fivetran_deleted` is true).
- Threads and customers deleted in Plain are soft deleted on a later sync, using Plain's lists of deletions. Only deletions after your first sync are found, and for threads only those after the workspace's deletion audit log was enabled. Rows that refer to a deleted row are not marked, so to leave out a deleted customer's threads, join `threads` to `customers` and filter on `_fivetran_deleted`.
- Each sync reads the IDs of deleted accounts and soft deletes matching warehouse rows. This also repairs previously synced accounts.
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
| `labelType:read`      | Label types, as the IDs on threads        |
| `tier:read`           | Tiers, as the IDs on threads and accounts |
| `customerSurvey:read` | Survey responses, as the CSAT columns     |

`customer:read` must apply to every customer. Plain lists deleted customers only to a key that can read all of them, and a key limited to some customers fails the sync with an error that says so. Save & Test checks that the key works, has all of these and can read the lists of deleted threads and customers, and it names anything missing.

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

To upgrade, read the release notes, then run `fivetran deploy` again with the same connection name from a checkout of the new tag. Pass `--python` again, and `--yes` to skip the overwrite prompt. Fivetran's [deployment docs](https://fivetran.com/docs/connector-sdk/deploying-connectors) cover CI/CD and the other options.

## Configuration

| Key                | Required | Value                                                                                           |
| ------------------ | -------- | ----------------------------------------------------------------------------------------------- |
| `api_key`          | Yes      | A Plain API key (`plainApiKey_…`) with the [permissions](#permissions) above.                   |
| `region`           | No       | The region of the workspace. `uk` is the only supported value.                                  |
| `sync_from`        | No       | An ISO date such as `2026-01-31`. Threads created before midnight UTC on this date are skipped. |

`sync_from` only filters threads. Set it before the first sync: changing it later does not read the threads it skipped. `configuration.example.json` shows the shape.

## IP Allowlist

Optional. If you restrict the API key to IP ranges in Plain, add Fivetran's addresses or syncs fail with a 403. Read them in Fivetran under the connection's Edit connection → IPs / Host Names; they depend on your destination's cloud provider and region and can change (see Fivetran's [IP address list](https://fivetran.com/docs/security-and-privacy/ips)). With Hybrid Deployment, allow your own environment's outbound addresses instead. Save & Test also calls Plain, so lift the restriction while you test if it fails with a 403.

## Key Rotation

A machine user can hold more than one API key, so you can rotate without downtime. Add a new key to the same machine user in Plain, with the same permissions and IP allowlist. In Fivetran, paste it into the connection (Settings → Edit connection → API key) and run Save & Test, or run `fivetran configuration` and redeploy with `--configuration`. Once a sync has succeeded, delete the old key in Plain. If a key has been exposed, delete it straight away; syncs fail until the new key is in place.

## Local Development

Use a virtualenv with Python 3.11 or later and the Connector SDK installed as described in [Deploy to Fivetran](#deploy-to-fivetran). To sync a real workspace locally, put your configuration in `configuration.json` (gitignored, since it holds the API key) and run `python connector.py`. This is a debug run: it writes the rows to a local DuckDB file, `files/warehouse.db` (gitignored), and sends nothing to Fivetran or your warehouse.

With the same virtualenv active, run `python .github/tests/smoke.py` to exercise the connector without credentials. It runs an initial sync and a follow-up sync against a synthetic workspace, then checks the account and user deletion flags in a temporary DuckDB warehouse.
