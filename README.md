# Tally

**Free, open-source, self-hosted polls for Slack.** It works like Polly, with no SaaS, no per-seat pricing,
no analytics and no data leaving your infrastructure.

```
📊 Where should we go for the offsite?
Choose one  ·  ⏰ Closes Fri, Dec 11 at 5:00 PM
───────────────────────────────────────────────
1️⃣ Lake cabin                                         [ Vote ]
   `███████░░░░░` 58%  ·  7 votes
   @ana @ben @chen @dev @eli @fay @gus
2️⃣ City hotel                                         [ Vote ]
   `█████░░░░░░░` 42%  ·  5 votes
   @hal @ivy @jo @kai @lu
───────────────────────────────────────────────
12 people voted  ·  Poll by @sam                         ⋯
```

## Why Tally

- **Private by design.** No telemetry, no analytics, no third-party calls. Tally only talks to
  `slack.com`. It requests three bot scopes (`commands`, `chat:write`, `chat:write.public`), so it
  **cannot read your messages, channels or user profiles**. See [PRIVACY.md](PRIVACY.md).
- **Truly anonymous polls.** Anonymous votes are stored as a keyed one-way hash per poll, never
  as a user ID. Not even a database admin can see who voted for what.
- **Data expires.** Closed polls are deleted from the database after 30 days by default.
- **No ingress needed.** The default **Socket Mode** opens an outbound WebSocket to Slack, so you
  need no public URL, load balancer or TLS certificate. Run it in a private cluster.
- **Tiny and boring to run.** It's one small Python process with two dependencies (Slack's official
  SDK). SQLite on a PVC by default, or Postgres for HA. It runs as non-root with a read-only root
  filesystem, restricted Pod Security, and a NetworkPolicy that allows only DNS + HTTPS egress.

## Features

| | |
|---|---|
| Quick polls | `/poll "Lunch?" "Pizza" "Tacos" "Sushi"` |
| Poll builder | `/poll` with no arguments opens a dialog (question, options, channel, settings) |
| Single or multiple choice | `--multiple`, or `--limit 2` for "pick up to 2" |
| Anonymous | `--anonymous`: results show counts only; voters get a private confirmation |
| Hidden results | `--hide-results`: counts are revealed when the poll closes |
| Deadlines | `--close-in 2h` (`30m`, `2h`, `3d`, `1w`); polls close and lock themselves |
| Change your vote | Click again to remove; in single-choice polls a new click switches your vote |
| Poll menu (⋯) | *Show my vote* (anyone), *Close poll* / *Delete poll* (creator or configured admins) |
| Up to 20 options | Live bar chart, percentages, and voter list for non-anonymous polls |

Type `/poll help` in Slack for the full syntax.

---

## Quick start (Kubernetes + Helm, ~5 minutes)

### 1. Create the Slack app

1. Go to <https://api.slack.com/apps> → **Create New App** → **From an app manifest**.
2. Pick your workspace and paste [`slack/manifest.socket-mode.yaml`](slack/manifest.socket-mode.yaml).
3. **Basic Information → App-Level Tokens → Generate**, add the scope `connections:write`.
   Copy the `xapp-…` token.
4. **Install App** → install to your workspace. Copy the **Bot User OAuth Token** (`xoxb-…`).

### 2. Build and push the image

```bash
docker build -t registry.example.com/tally:0.1.0 .
docker push registry.example.com/tally:0.1.0
```

(Or push a `v*` tag to GitHub. The included workflow publishes multi-arch images to GHCR.)

### 3. Install

```bash
helm install tally deploy/helm/tally -n tally --create-namespace \
  --set image.repository=registry.example.com/tally \
  --set slack.botToken=xoxb-... \
  --set slack.appToken=xapp-...
```

For production, keep secrets out of Helm values: create a Secret with your secrets manager
(External Secrets, Sealed Secrets, Vault…) and pass `--set existingSecret=tally-secrets`. It must
contain `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN` and `TALLY_ANON_KEY` (`openssl rand -hex 32`).

### 4. Use it

Type `/poll help` in any channel. In private channels, `/invite @Tally` first.

### Without Helm

```bash
cp deploy/kustomize/secrets.env.example deploy/kustomize/secrets.env   # fill it in
kubectl apply -k deploy/kustomize
```

### Anywhere else (Docker, Nomad, a VM)

```bash
docker run -d --name tally -v tally-data:/data \
  -e SLACK_BOT_TOKEN=xoxb-... -e SLACK_APP_TOKEN=xapp-... -e TALLY_ANON_KEY=$(openssl rand -hex 32) \
  registry.example.com/tally:0.1.0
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
automatically on startup.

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

```bash
python -m venv .venv && . .venv/bin/activate
make dev
make test                                   # SQLite only
TALLY_TEST_POSTGRES_URL=postgresql://localhost/tally make test   # + Postgres
```

The test suite includes end-to-end tests that send signed Slack requests through the real Bolt
app against an in-process fake Slack API, so you can run it without a Slack workspace.

To try it against a real workspace, put your tokens in `.env` and run `make run`.

## Roadmap ideas

Contributions welcome: let participants add options, App Home with "my open polls", a scheduled
reminder for non-voters in a channel, CSV export for the poll creator, Prometheus metrics (aggregate
counts only), and localisation.

## License

MIT
