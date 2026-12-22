# Execution and recovery

Each claim uses a 240-second lease with a random fencing token. SQLite serializes writes with BEGIN IMMEDIATE. PostgreSQL skips locked work. Claims charge an attempt. Valid saves extend the lease. A stale worker cannot commit its output after a new lease, pause or cancellation. A process signal requests shutdown after current work.

The default run deadline is 900 seconds. Limits include 15 decisions, six successful steps, three attempts and two corrections. Failed reads may be replanned. Retryable failures use exponential delay and jitter. A durable external intent is consumed before dispatch. A crash after that point requires operator reconciliation. Local artifact bytes and their observations commit together. Writes are never automatically replayed following an uncertain delivery.

Pause and clarification freeze elapsed time for their wait. Approval expiry runs separately. Retry and fork create a new run from eligible manual read-only checkpoints with no writes, pending or parallel work. For native search, sample inbox, observation and read-only Nexus search or extraction, offloaded results are copied from the same owner and source run into new run-scoped records with fresh IDs. Interrupted delegates retain their reserved budget. Cancellation is cooperative at boundaries. A blocking request may finish at its own timeout.
