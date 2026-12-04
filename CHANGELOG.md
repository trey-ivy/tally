# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - unreleased

First public release.

### Added

- `/poll "Question" "Option" ...` quick polls, and `/poll` with no arguments to open a poll builder
  dialog with channel picker, settings, max choices and auto-close.
- Single choice, multiple choice (`--multiple`) and "pick up to N" (`--limit N`).
- Anonymous polls (`--anonymous`) that store only a per-poll HMAC of the voter, never a user ID.
- Hidden results until the poll closes (`--hide-results`).
- Deadlines (`--close-in 30m|2h|3d|1w`), with polls closing exactly once across replicas.
- Poll menu: *Show my vote*, and *Close* / *Delete* for the creator and configured admins.
- Private confirmations that name the poll, so they still make sense at the bottom of a busy channel.
- Automatic deletion of closed polls after a retention period (default 30 days), and of poll data
  whose Slack message was deleted.
- Socket Mode (default, no ingress needed) and HTTP mode with request signature verification.
- SQLite (single replica) or Postgres (multiple replicas) storage.
- Helm chart and Kustomize manifests: non-root, read-only root filesystem, "restricted" Pod
  Security, and a NetworkPolicy limited to DNS, HTTPS and Postgres egress.
- Multi-arch container image (amd64, arm64) on `ghcr.io/trey-ivy/tally`.

[Unreleased]: https://github.com/trey-ivy/tally/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/trey-ivy/tally/releases/tag/v0.1.0
