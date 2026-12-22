# Decisions
0. Keep the existing modular monolith. One owner is a tenant. Avoid a second workflow database. Use an explicit projection for client-visible phases, retaining lease states for compatibility.

1. Retain lease states and project model/tool waits in checkpoint metadata

2. Share canonical discovery and revalidate before dispatch

3. Scope memory and compressed context to the run and tenant

4. Use dependency checks and stable priority ordering with a fenced lease per worker

5. Persist validated artifact bytes and digest in additive migration 0003

6. Select trusted versioned skills only when their required tools are authorized

7. Keep the existing React workspace and project the runtime into its timeline and conversation

8. Use isolated SQL and browser fixtures, a controlled PostgreSQL cluster and an explicit optional archive export
