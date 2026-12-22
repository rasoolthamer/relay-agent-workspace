# Model gateway

CompatibleModel maps provider IDs through the server registry, sends a streaming chat completion and validates one Pydantic Decision. The default configured endpoint uses HTTPS. Local Ollama uses a loopback endpoint and a JSON schema. The demo adapter runs deterministic integration fixtures. Provider-specific keys stay on the server. Inspect the grouped catalog in the composer.

The gateway meters request events, reported tokens or a conservative reservation, and configured estimated cost. Usage does not equal provider credit. The worker can switch once during a retryable model failure when RELAY_MODEL_FALLBACKS maps the original ID to a distinct zero-price route at the same provider. The default mapping is empty. A provider may itself route requests to other hosts. Unknown usage costs, free quotas and actual billing require separate operator monitoring. Native non-compatible protocols and per-account key vaults remain outside this adapter.

## User-selected backup models

Auto switch is off by default. The composer sends an ordered backups array of up to twelve other available free, local or quota models for manual requests. Quota models may incur charges. Selection lasts while the workspace component is open. Providers see ordinary model context, including eligible memory, tool output and up to the last 1,600 characters of an interrupted answer. Reconsider backup choices before sharing confidential material.

An output cap, interrupted stream or exhausted provider quota can advance the route in the same run. For quota errors a different provider is preferred. Only streamed finish text is resumed. A partial tool decision never authorizes a call. The continuation must be answer-only. Exact overlapping suffixes are trimmed, but semantic continuity cannot be guaranteed. Each route is attempted once in the backup chain. The overall budget and deadline remain in force. Activity shows model_switched and the active model. This is separate from operator fallback for transient errors.

Malformed SSE frames, invalid JSON and schema-invalid model decisions now enter bounded recovery. Activity reports invalid_stream, invalid_json or invalid_decision. Only confirmed interruption text can enter the partial answer buffer. An invalid response contributes no draft or tool invocation. Without selected backups the worker requests one correction within the available budget. Explicit content filters do not trigger switching.
