# Parallel specialists

The parent may propose two or three independent ready tasks using delegate. A child receives a role, objective, tool subset, ID, deadline and token allowance. It has a new context with no parent conversation, stored memories or recursive delegation. A child may not page arbitrary parent observations. Each tool goes through discovery, permission and argument checks. The parent reserves the sum of child allocations before fan-out.

The executor uses at most three threads. Each child has at most four decisions, two read results and an 85-second cooperative deadline. The parent persists structured outcomes as they finish, including evidence previews and measured tokens. A restarted worker preserves confirmed outcomes and reports interrupted delegates without replay. No general child-to-child messaging or independent durable child process is provided. Use delegation only when the work can actually be separated.
