# Local deployment

Use the [README](../README.md) for a clean checkout. Run npm ci and npm run build from frontend. From backend install requirements.txt in a Python 3.13 virtual environment, set DATABASE_URL consistently, run python -m alembic upgrade head and start separate API and worker processes. Keep the API bound to loopback. The local default is demo mode. Compose has separate PostgreSQL, migration, API and worker services. The Linux broker is optional and separate.

For this Windows workspace, start the following in two PowerShell terminals from outputs/relay. The existing sibling Nexus checkout must be trusted, configured and serving. Omit the final two arguments on each line for standalone mode.

```powershell
.\Run-Local.ps1 api -NexusRoot 'C:/Users/Administrator/Documents/Codex/2026-12-15/files-pasted-by-the-user-master'
.\Run-Local.ps1 worker -NexusRoot 'C:/Users/Administrator/Documents/Codex/2026-12-15/files-pasted-by-the-user-master'
```

The launcher reads the local settings file and points stdio at the sibling bridge. It requires an existing work/relay-venv, local .env and migrated work/relay-user-demo.db outside the source tree. The launcher only imports selected environment settings. Configure other integrations through process environment. Check http://127.0.0.1:18776/api/health and the worker log separately.

Before shared hosting, replace demo secrets, disable open registration at the perimeter, provision managed credentials, isolate untrusted work, configure TLS, backups, log access and monitoring. Exercise recovery and load testing. Do not expose the local developer server directly.
