# Relay repository guidance

- Run backend commands from `backend` and frontend commands from `frontend`.
- Start with graph project and generation checks when the codebase-memory MCP server is available. Verify coverage for evidence paths and read partial, stale, or missing ranges from source.
- Treat every application account as its own workspace. Scope all owner data at the first server-side query. Test cross-workspace denial for new endpoints.
- The model proposes bounded, validated actions. Keep action authorization and confirmation of provider results in the worker and tool boundaries.
- External writes require a one-time approval bound to the account, tool version, and exact arguments. Preserve the durable intent recorded before dispatch.
- Keep public progress limited to state, action names, and confirmed outcomes. Keep provider secrets and model reasoning out of logs and run events.
- Add an Alembic revision for schema changes and leave applied revisions immutable.
- Run `python -m pytest` and `npm run build` before handing off application changes.

