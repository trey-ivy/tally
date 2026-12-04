# Security policy

## Reporting a vulnerability

**Please don't open a public issue for security problems.** Report them privately through GitHub:
<https://github.com/trey-ivy/tally/security/advisories/new> (or **Security → Report a
vulnerability** on the repository page).

Please include what you found, how to reproduce it, and the impact you expect. You should get a
reply within a week. We'll keep you updated while we work on a fix and credit you in the advisory
unless you'd rather stay anonymous.

## What counts

Anything that breaks the guarantees in [PRIVACY.md](PRIVACY.md) is in scope. For example:

- linking an anonymous vote to a person without `TALLY_ANON_KEY`
- user IDs, poll content or tokens appearing in logs at the default level
- forged or replayed Slack requests being accepted in HTTP mode
- closing, deleting or voting on polls you shouldn't be able to
- the container or Helm chart weakening the documented hardening

Out of scope: issues that require an already-compromised cluster, database plus `TALLY_ANON_KEY`,
or Slack workspace admin access, and running with `TALLY_LOG_LEVEL=DEBUG`, which is documented to
log raw payloads.

## Supported versions

Security fixes go into the latest release.
