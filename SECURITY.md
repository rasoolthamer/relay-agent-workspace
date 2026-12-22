# Relay security

Run locally with synthetic tasks until the [deployment gates](docs/security.md) and [verification report](docs/verification-report.md) have been reviewed. Keep operator tokens server-side, use separate credentials per integration, and rotate exposed secrets. Treat saved prompts, tool results, exported files and backups as private.

Report issues to the installation owner using a private channel. Include the affected release, synthetic reproduction, observed behavior and expected restriction. Exclude tokens, email contents, cookies and production database extracts. Disable affected integrations during investigation. Check pending actions before retrying any outside write.
