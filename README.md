# Tally

**Free, open-source, self-hosted polls for Slack.** It works like Polly, with no SaaS, no per-seat pricing,
no analytics and no data leaving your infrastructure.

<p align="center">
  <img src="docs/poll.png" width="640"
       alt="A Tally poll in Slack: 'Where should we go for the offsite?' with three options, Vote buttons, a closing date and a menu">
</p>

## Why Tally

- **Private by design.** No telemetry, no analytics, no third-party calls. Tally only talks to
  Slack (and your Postgres, if you use one). It requests three bot scopes (`commands`, `chat:write`, `chat:write.public`), so it
  **cannot read your messages, channels or user profiles**. See [PRIVACY.md](PRIVACY.md).
- **Truly anonymous polls.** Anonymous votes are stored as a keyed one-way hash per poll, never
  as a user ID. A database admin can't see who voted for what without also having the separate
  hashing key (see [PRIVACY.md](PRIVACY.md)).
- **Data expires.** Closed polls are deleted from the database after 30 days by default.
- **No ingress needed.** The default **Socket Mode** opens an outbound WebSocket to Slack, so you
  need no public URL, load balancer or TLS certificate. Run it in a private cluster.
- **Tiny and boring to run.** It's one small Python process with two dependencies (Slack's official
  SDK). SQLite on a PVC by default, or Postgres for HA. It runs as non-root with a read-only root
  filesystem, restricted Pod Security, and a NetworkPolicy that allows only DNS, HTTPS and (if used) Postgres egress.

## Features

| | |
|---|---|
| Quick polls | `/poll "Lunch?" "Pizza" "Tacos" "Sushi"` |
| Poll builder | `/poll` with no arguments opens a dialog (question, options, channel, settings) |
| Single or multiple choice | `--multiple`, or `--limit 2` for "pick up to 2" |
| Anonymous | `--anonymous`: results show counts only; voters get a private confirmation that names the poll |
| Hidden results | `--hide-results`: counts are revealed when the poll closes |
| Deadlines | `--close-in 2h` (`30m`, `2h`, `3d`, `1w`); polls close and lock themselves |
| Change your vote | Click again to remove; in single-choice polls a new click switches your vote |
| Poll menu (⋯) | *Show my vote* (anyone), *Close poll* / *Delete poll* (creator or configured admins) |
| Up to 20 options | Live bar chart, percentages, and voter list for non-anonymous polls |

Type `/poll help` in Slack for the full syntax.

| Anonymous poll | Poll builder (`/poll`) |
|---|---|
| <img src="docs/anonymous.png" width="420" alt="An anonymous poll showing vote counts only, with a private 'your vote is now OK' confirmation below it"> | <img src="docs/builder.png" width="360" alt="The 'Create a poll' dialog with question, options, channel picker and settings"> |

---

## Quick start (Kubernetes + Helm, ~5 minutes)

### 1. Create the Slack app

1. Go to <https://api.slack.com/apps> → **Create New App** → **Paste a manifest**, and pick your workspace.
2. On the **YAML** tab, replace the contents with [`slack/manifest.socket-mode.yaml`](slack/manifest.socket-mode.yaml)
   → **Next** → **Create**. (If another app in your workspace already uses `/poll`, change the command
   in the manifest and set `TALLY_COMMAND` / `slack.command` to match.)
3. **Basic Information → App-Level Tokens → Generate Token and Scopes**, add the scope
   `connections:write`, and copy the `xapp-…` token.
4. **Install App → Install to *workspace***, and copy the **Bot User OAuth Token** (`xoxb-…`).

### 2. Install

```bash
helm install tally deploy/helm/tally -n tally --create-namespace \
  --set slack.botToken=xoxb-... \
  --set slack.appToken=xapp-...
```

This uses the published multi-arch image `ghcr.io/trey-ivy/tally` (amd64 and arm64). To build your
own instead: `docker build -t registry.example.com/tally:0.1.0 .`, push it, and add
`--set image.repository=registry.example.com/tally --set image.tag=0.1.0`.

**Storage:** SQLite needs block storage (`ReadWriteOnce`); its locking is unreliable on NFS. If your
cluster's default StorageClass is NFS-based, add `--set persistence.storageClass=<block class>`
(for example `local-path` on k3s, or your cloud's disk class).

For production, keep secrets out of Helm values: create a Secret with your secrets manager
(External Secrets, Sealed Secrets, Vault…) and pass `--set existingSecret=tally-secrets`. It must
contain `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN` and `TALLY_ANON_KEY` (`openssl rand -hex 32`), plus
`TALLY_DATABASE_URL` if you use Postgres. If you let the chart generate the anonymous-vote key,
note that GitOps tools that render without cluster access (Argo CD, `helm template`) would generate a
new one on every render: use `existingSecret` or set `anonKey` there.

### 3. Use it

Type `/poll help` in any channel. In private channels, `/invite @Tally` first.

### Without Helm

```bash
cp deploy/kustomize/secrets.env.example deploy/kustomize/secrets.env   # fill it in
kubectl apply -k deploy/kustomize
```

This creates a `tally` namespace that enforces the "restricted" Pod Security level. The PVC uses your
default StorageClass. If that's NFS, add `storageClassName` to `deploy/kustomize/pvc.yaml` (see
**Storage** above).

### Anywhere else (Docker, Nomad, a VM)

```bash
docker run -d --name tally -v tally-data:/data \
  -e SLACK_BOT_TOKEN=xoxb-... -e SLACK_APP_TOKEN=xapp-... -e TALLY_ANON_KEY=$(openssl rand -hex 32) \
  ghcr.io/trey-ivy/tally:0.1.0
```

---

## Configuration

All configuration is via environment variables. Any secret can be read from a file by adding `_FILE`
(e.g. `SLACK_BOT_TOKEN_FILE=/run/secrets/bot`).

| Variable | Default | Description |
|---|---|---|
| `SLACK_BOT_TOKEN` | *required* | Bot token, `xoxb-…` |
| `SLACK_APP_TOKEN` | | App-level token, `xapp-…`. If set, Tally runs in **Socket Mode** |
| `SLACK_SIGNING_SECRET` | | Required for **HTTP mode** (when no app token is set) |
| `TALLY_ANON_KEY` | *required* | ≥32 random chars; HMAC key for anonymous voter hashes. Keep it stable |
| `TALLY_DATABASE_URL` | `sqlite:///data/tally.db` | `sqlite:///path` or `postgres://user:pass@host/db` |
| `TALLY_COMMAND` | `/poll` | Must match the slash command in your Slack app |
| `TALLY_RETENTION` | `30d` | Delete closed polls after this long. `0` keeps them forever |
| `TALLY_MAX_POLL_AGE` | *(off)* | Auto-close polls with no deadline after e.g. `90d` |
| `TALLY_ADMIN_USERS` | | Comma-separated Slack user IDs that may close/delete any poll |
| `TALLY_LISTEN_ADDR` | `0.0.0.0:8080` | Health endpoints (`/healthz`, `/readyz`) and, in HTTP mode, `/slack/events` |
| `TALLY_LOG_LEVEL` | `INFO` | `DEBUG` logs raw Slack payloads. Avoid in production |
| `HTTPS_PROXY` | | Route Slack traffic through a corporate egress proxy |

### Socket Mode vs HTTP mode

| | Socket Mode (default) | HTTP mode |
|---|---|---|
| Network | Outbound WebSocket only | Slack must reach `https://<host>/slack/events` |
| Needs | `SLACK_APP_TOKEN` | `SLACK_SIGNING_SECRET` + Ingress + TLS |
| Manifest | `slack/manifest.socket-mode.yaml` | `slack/manifest.http.yaml` |

HTTP mode with Helm: `--set slack.mode=http --set slack.signingSecret=... --set ingress.enabled=true`.
The Ingress exposes only `/slack/events`; every request's Slack signature is verified.

### High availability (Postgres)

SQLite allows a single replica (the chart enforces this and uses a `Recreate` strategy). To run several:

```bash
helm upgrade tally deploy/helm/tally --reuse-values \
  --set database.type=postgres \
  --set database.postgresUrl='postgres://tally:...@pg.db.svc:5432/tally?sslmode=require' \
  --set replicaCount=2
```

Votes are applied in a row-locked transaction, and scheduled closes use
`UPDATE … RETURNING`, so each poll closes exactly once across replicas. The schema is created
automatically on startup, so the database user must own the database or have `CREATE` on schema
`public` (not granted by default since Postgres 15):

```sql
CREATE ROLE tally LOGIN PASSWORD '...';
CREATE DATABASE tally OWNER tally;
```

URL-encode special characters in the password. The chart's NetworkPolicy allows egress on port 5432
to any destination; narrow it with `networkPolicy.postgresTo`.

---

## How it works

```
 Slack ──(Socket Mode WebSocket / HTTPS)──► tally pod ──► SQLite (PVC) or Postgres
   ▲                                            │
   └──────── chat.postMessage / chat.update ────┘
```

- `/poll …` → parse → store the poll → `chat.postMessage` with Block Kit buttons.
- Vote click → atomic toggle in the DB → re-render → `chat.update`.
- A background loop closes polls at their deadline and purges expired data hourly.

Code layout: `src/tally/` contains `parse.py` (command syntax), `render.py` (Block Kit),
`store.py` (SQL), `service.py` (poll logic), `app.py` (Slack wiring) and `__main__.py` (server,
health checks, housekeeping).

## Development

Requires Python 3.11+.

```bash
python -m venv .venv && . .venv/bin/activate
make dev
make test                                   # SQLite only
TALLY_TEST_POSTGRES_URL=postgresql://localhost/tally make test   # + Postgres
```

The test suite includes end-to-end tests that send signed Slack requests through the real Bolt
app against an in-process fake Slack API, so you can run it without a Slack workspace.

To try it against a real workspace, put `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN` and `TALLY_ANON_KEY` in
`.env` (git-ignored; never commit it) and run `make run`. Stop any other running copy first: two
Socket Mode connections on the same app token split Slack's events between them.

See [CONTRIBUTING.md](CONTRIBUTING.md) for the project's ground rules and release process.

## Roadmap ideas

Contributions welcome: let participants add options, App Home with "my open polls", a scheduled
reminder for non-voters in a channel, CSV export for the poll creator, Prometheus metrics (aggregate
counts only), and localisation.

## Security

Please report vulnerabilities privately, as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE) © Dennis T Ivy Jr.
