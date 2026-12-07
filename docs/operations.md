# Operating the Plain connector

## Sync behavior

- **Timelines.** Each changed thread returns its 50 newest eligible entries. Paging continues until it reaches the sync window. Edits on quiet threads and backdated imports can fall outside that window. Label names refresh when the thread is read again.
- **Deletions.** Plain reports thread and customer deletions from the first sync onward. Thread coverage also depends on when deletion auditing began. To exclude a deleted parent’s children, join to the parent and filter on `_fivetran_deleted = false`. Individually deleted timeline entries remain in the warehouse.
- **Full scans.** Customers are reread weekly to catch backdated imports. Daily account scans catch erased accounts. Each sync refreshes users and soft deletes missing or deleted ones.

## Thread event content

Turning off `include_message_bodies` clears body fields on entries read afterward. Email subjects and visible recipients, attachment IDs, custom entry titles, and thread and customer event content remain. Internal notes keep their text when enabled. Enabling content or restoring permission does not backfill history.

## Removing previously synced content

1. Pause the connection and turn off `include_message_bodies`.
2. Clear existing body fields in your destination, including on soft-deleted rows. Apply your retention policy to downstream copies and backups.
3. In Snowflake, run this read-only check with your schema name. Resume the connection when it returns no rows.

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

## IP allowlist

For a hosted connection, use the addresses under **Edit connection → IPs / Host Names**. For Hybrid Deployment, allow the agent’s outbound IP. Local tests use your own outbound IP. If the correct address is allowed and a request still returns 403, check the key’s permissions. [Fivetran IP addresses](https://fivetran.com/docs/security-and-privacy/ips)

## Key rotation

Create a key on the same Plain machine user with the same permissions and IP allowlist. Update the key in Fivetran, run **Save & Test**, and revoke the old key after a successful sync. Revoke an exposed key immediately.
