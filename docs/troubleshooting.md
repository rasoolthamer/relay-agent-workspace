# Troubleshooting

- Empty timeline or a queued task that never starts. Confirm the worker and API share DATABASE_URL, run migrations and inspect worker logs. Health only checks API and database connectivity.
- Model rejected. Check the selected model is available and allowed by RELAY_AGENT_PROFILE. Inspect quota events and credentials locally. Prefer a short non-sensitive prompt. Provider throttling may continue after retries.
- Tool rejected. Inspect canonical names and the discovered schema. Check owner registration, connection, manual versus background scope and read restrictions. A prior success never extends permission.
- Nexus missing. Check the sibling service health and its registration owner. Start both roles with the same NexusRoot. Distinguish RSS hits from Nexus extraction. If discovery finds unrelated hosts, refine the query and verify primary links independently.
- Missing completion. Resolve clarification, outstanding plan steps, source gaps and approval requests. Do not approve a changed account or reissue an uncertain delivery.
- File rejected. Use supported extensions, valid CSV or JSON, nonempty content and bounded text. PDF needs Arial on Windows or DejaVu Sans on Linux. A digest mismatch must be investigated using a trusted backup.
- Sandbox absent. Keep it off until a separately isolated runner passes its live tests. There is no fallback to running model code directly on the host.
