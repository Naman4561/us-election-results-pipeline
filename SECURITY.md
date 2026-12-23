# Security policy

## Supported versions

Only the `main` branch is maintained. Older commits and branches do not receive fixes.

## Reporting a vulnerability

Please report security problems privately through GitHub: open the repository's **Security** tab
and choose **Report a vulnerability**. Do not open a public issue, pull request or discussion for a
security problem.

A useful report says what is affected (a file, a command or the public dashboard), how to reproduce
it, and what an attacker could do with it. You can expect an acknowledgement within a week. Fixes
are made on `main`, and the report is credited unless you ask otherwise.

## Scope

In scope:

- The code in this repository: collectors, parsers, loading, publication, the dashboard and the
  deployment tooling.
- The public dashboard's API, for example a way to read unpublished data or to change what is served.
- Secrets or private operational details committed to the repository.

Out of scope:

- A vote count that differs from the official source. That is a data error rather than a security
  problem; please open an ordinary issue with a link to the official source.
- Denial-of-service testing, automated scanning or load testing against the production host.
- Problems in third-party dependencies that are already publicly known, unless this project uses them
  in a way that makes them exploitable.

Please test only against a local copy (see [Try the dashboard](README.md#try-the-dashboard)), not the
production host.
