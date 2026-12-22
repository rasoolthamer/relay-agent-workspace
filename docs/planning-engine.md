# Planning and progress

A model can answer directly, call once, propose a plan, revise it, batch independent reads or delegate independent subtasks. PlanStep has an objective, zero-based dependencies, priority 0–10, required tool names and success criteria. A plan holds at most six tasks. graphlib validates dependencies and cycles. Within a ready wave higher priorities appear first. Ready indices guide the model. Every execution rechecks prerequisites and completed indices.

Completed tasks must remain unchanged during replanning. Unchanged tasks keep stable IDs. One successful authorized action marks its task complete. Required tool lists restrict eligible tools. Free-text criteria are guidance, not an executable assertion. Verification checks outstanding steps separately. The model still chooses actions and order within the ready set. Default replan limit is three.
