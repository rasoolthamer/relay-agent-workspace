# SQL persistence

The original tables remain intact. 0001_initial holds users, sessions, runs, events, memories, approvals, schedules, connections, triggers, counters and text artifacts. 0002_observations introduced owner- and run-scoped offloads. 0003_files adds artifact_files with a cascading artifact reference and an approval cleanup index. Use alembic upgrade head with workers drained.

New files have an immutable payload, digest, version counter per title within a run, and ID. Join to artifacts for title, created timestamp and run provenance. Legacy text files continue to download without conversion. The primary store remains SQL. Optional S3Archive.from_env().export(engine, owner_id, artifact_id) copies one newly validated file with operator credentials. Install requirements-archive.txt only for the exporting process. Set RELAY_ARCHIVE_BUCKET and optionally RELAY_ARCHIVE_ENDPOINT to a trusted HTTPS endpoint.

Run checkpoint JSON contains current task IDs, steps, discovery schemas, charges and execution state. The stored checkpoint is replaced on commit. Runtime version and checkpoint ID identify the latest revision. There is no immutable full snapshot history or arbitrary time travel. Event sequence numbers are projected from ordered events. PostgreSQL is preferred for competing workers. [Rollout and recovery](migration-plan.md).
