# Security boundaries

Sessions use opaque HttpOnly cookies. API mutations require X-Relay-Request except authenticated webhook intake. Every user-data query starts with an owner predicate. Workspace isolation currently means one account per owner. There is no shared team membership model. Enforce TLS and secure cookies outside local development.

Approvals bind the exact action, arguments, account, schema fingerprint and version. A pending approval expires after RELAY_APPROVAL_SECONDS, default 900. Resolution checks expiry immediately. Worker cleanup checks waiting requests periodically. A worker rechecks the account, definition, pending action and lease before dispatch. Reconcile uncertain deliveries directly with the provider. Never use a new run as an automatic retry for an uncertain write.

MCP stdio is trusted operator code. Restrict executable paths, arguments and environment mappings. Streamable HTTP uses operator registration and network restrictions. Treat all returned text as untrusted. Keep unrelated secrets out of child environments. User prompts, saved documents and observations may contain personal information. Pattern-based redaction is incomplete. Protect database snapshots and logs. Rotate leaked keys and OAuth secrets and invalidate old credentials. No secret rotation is performed by setup.

The optional Linux broker has a separate trust boundary. It requires gVisor, offline networking, a read-only root, temporary storage, process limits, half a CPU, 128 MiB memory and a 15-second process deadline. Keep the container socket out of API and worker processes. See [operations](../OPERATIONS.md). Test live isolation before enabling. The Windows host did not provide this environment.

Download responses require ownership and verify stored SHA-256 before serving newly rendered files as attachments. The S3 adapter is an explicit operator export with a conditional upload, AES256 server-side encryption and byte readback. Its object key is derived from workspace, artifact and version. It does not synchronize deletion. Configure IAM, retention and deletion policies before use.
