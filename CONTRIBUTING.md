# Contributing to Tally

Thanks for helping! Bug reports, fixes and small focused features are all welcome. For anything
larger, please open an issue first so we can agree on the approach.

## Ground rules

Privacy is the point of this project. Changes must keep these true:

- **Slack scopes stay at** `commands`, `chat:write`, `chat:write.public`. No event subscriptions,
  no `users:read`, no history scopes.
- **No telemetry, analytics or update checks.** Tally talks only to Slack (and Postgres, if used).
- **No user IDs, poll content, IPs or raw payloads in logs** at INFO level or above.
- **Anonymous polls never store a raw user ID**, only the HMAC from `PollService.voter_key`.
- **Minimal dependencies.** Please discuss any new runtime dependency in an issue first.
- **Keep [PRIVACY.md](PRIVACY.md) accurate.** If behaviour changes, update it in the same PR.

## Development

Requires Python 3.11+.

```bash
python -m venv .venv && . .venv/bin/activate
make dev      # editable install with dev and Postgres extras
make lint     # ruff
make test     # SQLite
```

To include the Postgres tests:

```bash
docker run -d --name tally-pg -p 5432:5432 -e POSTGRES_PASSWORD=tally postgres:16
TALLY_TEST_POSTGRES_URL=postgresql://postgres:tally@localhost:5432/postgres make test
```

The end-to-end tests run the real Bolt app against a fake Slack API (`tests/fakeslack.py`), so no
Slack workspace is needed. To try a change in a real workspace, see "Development" in the README.

If you change the Helm chart, run `helm lint deploy/helm/tally --set existingSecret=x` and
`make helm-template`.

## Pull requests

- Keep PRs focused, and add or update tests for behaviour changes.
- CI must pass: lint and tests on Python 3.11–3.13 with SQLite and Postgres, Helm lint/template,
  and a Kustomize build.
- Add a line to the "Unreleased" section of [CHANGELOG.md](CHANGELOG.md) for user-visible changes.

## Releasing (maintainers)

1. Set the new version in `pyproject.toml`, `src/tally/__init__.py`, `deploy/helm/tally/Chart.yaml`
   (`version` and `appVersion`) and `deploy/kustomize/kustomization.yaml` (`newTag`). CI fails the
   release if they don't all match the tag.
2. Move the "Unreleased" changelog entries under the new version and date.
3. Tag `vX.Y.Z` and push the tag. CI publishes `ghcr.io/trey-ivy/tally` for amd64 and arm64.

By contributing, you agree that your contributions are licensed under the [MIT License](LICENSE).
