# Security Policy

Only the latest release from `main` receives security fixes.

## Reporting a vulnerability

Report suspected vulnerabilities privately through this channel:

<!-- csarc-security-reporting-channel:start -->
mailto:justyn.jt.chen@tw.ey.com
<!-- csarc-security-reporting-channel:end -->

This repository is public. Do not open a GitHub Issue, Discussion, or pull
request for a vulnerability, and never post exploit details, secrets,
credentials, or personal data in a public channel.

## Response

Owner: @matheme-justyn.

The owner acknowledges a report within 3 business days and fixes
it, or gives the reporter a fix plan, within 30 days.
Roles and accounts: `docs/repository-roles.md`.

## Scope

This policy covers this repository, not third-party dependencies; report
those upstream. Dependabot and OSV-Scanner (`.csarc/scripts/verify-dependencies`)
also track dependency vulnerabilities. The scan checks every lockfile in the
repository and fails when it finds none, unless `languages` is empty.
