# Operating the Plain connector

## Sync behavior

- Accounts, customers and threads sync by `updated_at` with a short overlap. A weekly customer scan picks up backdated imports. Users are read in full each sync.
- Each changed thread includes its 50 newest eligible timeline entries. The connector pages further back until it reaches the start of the sync window. Internal notes, custom events, edits, survey requests, backdated messages, merged messages and linked issue changes can go unseen if the thread itself stays unchanged. A survey answer triggers a separate thread read. An imported thread discovered after the initial sync can have older entries beyond the cutoff.
- A thread read also refreshes its labels. Label-change events identify removals. Renaming a label type updates its stored name when the thread is next read.
- Finished workflows sync by `completed_at`. The entity ID points to a thread, or to the workspace for a scheduled workflow. Step results and credits are excluded.
- Thread and customer deletions come from Plain’s deletion lists, starting at your first sync. Thread deletions also depend on when the workspace’s deletion audit log was enabled. Filter joined parent rows on `_fivetran_deleted` to exclude their children. An individually deleted timeline entry keeps its warehouse row.
- Each sync reads deleted account IDs. A daily scan of active accounts catches accounts erased before their deletion was listed. It marks missing rows only after a successful sync. Deleted or missing users are soft deleted on each successful user refresh.
- The connector caps requests at 250 per minute and slows down as Plain’s available quota falls. During the initial sync, every 50 timeline entries beyond a thread’s first 50 cost another request.

## Thread event content

With `include_message_bodies` off, messages still have a row. The connector clears chat, Slack, Teams and discussion message text, Discord and help center Markdown, email body text and custom entry components. It keeps email subjects, senders and visible recipients, attachment IDs and custom entry titles. Thread and customer events keep their content. Internal notes keep their text when `include_internal_notes` is on.

`entry_type` uses Plain’s API names, such as `EMAIL`. The `entry` JSON uses the fields of that type. A new entry type becomes eligible when a connector release adds it. Turning on a content option or restoring its permission does not schedule a historical reread.

## Removing Previously Synced Content

Turning a setting off, redeploying, or a soft delete does not erase values already in your warehouse. A setting applies only to entries read from then on, and an entry is read again only when its thread changes and the entry is among those that read covers. A redeploy rewrites no rows. A soft delete sets `_fivetran_deleted` and keeps every other value. Cleanup is up to you, in your destination.

For example, to stop syncing message text and remove what was already synced:

1. Pause the connection in Fivetran, so no sync writes while you clean up.
2. Turn off `include_message_bodies`, in the setup form or with `fivetran configuration` and a redeploy with `--configuration`.
3. Find the affected `thread_events` rows:
   - Message text from before the change: rows whose `entry_type` is a message type listed in the query below and whose body field is not null. Set those body fields to null, as the connector writes them with the setting off.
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
