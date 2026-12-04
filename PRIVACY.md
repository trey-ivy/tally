# Privacy

Tally is built to collect as little as possible. Everything below runs inside **your** infrastructure.
The project maintainers never receive any data.

## What Tally can access

The Slack app requests exactly three bot scopes:

| Scope | Why |
|---|---|
| `commands` | Receive the `/poll` slash command |
| `chat:write` | Post and update poll messages |
| `chat:write.public` | Post polls in public channels without being invited first |

Tally subscribes to **no events** and has **no read scopes**. It cannot read messages, channel history,
user profiles, names, emails or files. Slack sends it only the slash commands, button clicks and
dialog submissions that people deliberately send to it.

## What Tally stores

| Data | Why | Removed when |
|---|---|---|
| Poll question, options and settings | To render the poll | Retention period after close (default 30 days), or on delete |
| Channel ID and message timestamp | To update the poll message | Same as above |
| Creator's Slack user ID | So only they (or configured admins) can close/delete | Same as above |
| Votes, **non-anonymous** polls: voter's Slack user ID + option | To show who voted | Same as above |
| Votes, **anonymous** polls: `HMAC-SHA256(TALLY_ANON_KEY, poll_id:user_id)` + option | Lets people change their vote and prevents double-voting, without recording who voted | Same as above |

Tally does **not** store names, emails, avatars, IP addresses, user agents, message contents
(other than the poll itself), or timestamps of individual votes.

If the poll message is deleted in Slack, Tally deletes the poll's data the next time it is touched.

## Anonymous polls: what's guaranteed

- The poll message shows only counts, never voters.
- The database holds a per-poll keyed hash instead of the user ID. Hashes for the same person differ
  between polls, so votes can't be linked across polls.
- Someone with **both** database access **and** `TALLY_ANON_KEY` could test candidate user IDs
  against the hashes. Treat the key like any other secret and keep it separate from database backups.
  If you can't vouch for a single deployment, rotating the key makes all existing anonymous hashes
  unlinkable. (Open anonymous polls then treat everyone as a new voter.)

## Logs

Tally logs poll IDs and error codes, never user IDs or poll content. The built-in HTTP server
doesn't log client IP addresses. `TALLY_LOG_LEVEL=DEBUG` makes Slack's SDK log raw payloads (which include
user IDs), so use it only for short debugging sessions.

## Network

Tally makes outbound HTTPS/WebSocket connections to Slack only (plus your Postgres, if used). It has no
telemetry, update checks or analytics. The Helm chart ships a NetworkPolicy that allows only DNS,
HTTPS and Postgres egress.
