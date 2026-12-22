# Workspace memory

Users explicitly save semantic, episodic or procedural entries in Memory. Manual Remember commands also persist a preference. Normalization and per-owner fingerprints deduplicate writes. Expired records are excluded at retrieval. Up to five matches from the most recent 100 candidates are ranked by word overlap and recency. Previous turns are a separate, bounded conversation input.

Uncheck Memory to suppress saved memory retrieval for a turn. This does not erase history or cancel an explicit save request. RELAY_MEMORY_MODE=disabled prevents worker recall and explicit agent saves. User management through the API remains available. PUT replaces one owned record, with the provided lifetime starting again at edit time. DELETE removes the specified memory. Existing run histories are retained. Vector indexing and autonomous consolidation remain open.
