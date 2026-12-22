# Agent loop

The queue is durable. One claim can execute multiple decisions. Context is rebuilt from the owner, checkpoint, current tool grants and task before every model call. Compatible models stream structured decisions. Only partial answer strings from a finish decision are projected to the browser. Drafts can change during verification.

```mermaid
stateDiagram-v2
 [*] --> queued
 queued --> running
 running --> running: decide / validate / observe / checkpoint
 running --> queued: retryable failure
 running --> waiting_user: clarify
 running --> waiting_approval: exact intent
 running --> paused
 queued --> paused
 paused --> queued: resume
 waiting_user --> queued: answer
 waiting_approval --> queued: approve
 waiting_approval --> denied
 waiting_approval --> timed_out
 running --> completed
 running --> partially_completed
 running --> timed_out
 running --> failed
 running --> cancelled
```

The diagram omits cancellation edges from waiting, paused and queued states. External dispatch blocks cancellation until the outcome is reconciled. Worker.process bounds retries and handles provider failures. Worker.advance performs one iteration. Worker.decide stages effects. The worker rejects premature completion with unfinished plan steps. Verification can request targeted correction before failing. Agent, memory, model, plan, tool, checkpoint and verification hooks use immutable boundary metadata. Attach a trusted observer when constructing Worker. Hook exceptions are not a policy override.
