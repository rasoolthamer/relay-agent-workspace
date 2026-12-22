# Context engineering

ContextManager.build composes objective, clarification, same-owner history, bounded memories, task graph, skills, artifacts, evidence and tool feedback. One selected schema is visible at a time. Previously discovered names survive successive tool calls. The permission catalog is rebuilt independently. Secrets matching known patterns are masked in model inputs and event details. Raw workspace documents and original prompts remain private data.

The default context ceiling is 16,000 UTF-8 JSON bytes. Budgeting uses conservative byte estimates for input and a separate output reservation. These estimates are not a tokenizer. Compaction clips old turns, discards lower priority history, removes earlier feedback, replaces large step bodies with references and reduces evidence to metadata. Required context that still exceeds the ceiling fails closed.

Observations over 1,800 bytes are stored under the owner and run. The maximum serialized observation is 131,072 bytes. Request successive 4,000-character pages through workspace.observation. Keep the original objective and authorization outside untrusted observations.

For workspace.observation, pass id copied from the step observation_id and optional offset (default zero). The router accepts observation_id as an unambiguous alias. Use next_offset with the original id to continue. An unnumbered read during a plan is a local context lookup with a limit of four successful pages per run. It replaces the prior page without marking an objective complete. A numbered observation counts as a plan step. Decision, token and time limits still apply. Schema errors report field names and constraints without parameter values. Successful tool outcomes reset consecutive correction counters.
