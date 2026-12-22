# Contributing

Read AGENTS.md, the [component map](docs/architecture.md) and the [status log](docs/implementation-status.md). Keep the model decision contract separate from authorization. Add a regression test for each failure path. Test with a second account whenever a data boundary changes. Use isolated demo fixtures and stub remote writes.

Run the [backend and frontend checks](docs/testing.md) from their respective directories. Use a new Alembic revision for schema changes. Never commit .env, runtime databases, provider output, personal data or local caches. Document integration requirements and actual live verification separately.
