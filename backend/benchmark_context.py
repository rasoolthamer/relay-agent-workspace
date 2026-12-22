"""Local replay. Alternating ASCII letters/digits are separate cl100k pre-token pieces."""

import json
import os

import tiktoken

from relay.harness import ContextManager
from relay.virtual import guard, units

encoder = tiktoken.get_encoding("cl100k_base")
raw_tokens = active_tokens = 0

os.environ["RELAY_CONTEXT_WINDOWS"] = '{"bench":250000}'
os.environ["RELAY_CONTEXT_LIMIT"] = "250000"
before = after = baseline = 0
manager = ContextManager()
for i in range(12):
    ctx = dict(
        prompt="retain instruction",
        plan=["verify"],
        steps=[
            dict(tool="terminal", observation_id=str(i), result="x1" * 110000),
            dict(tool="search", result="recent"),
        ],
    )

    def packet(c):
        return dict(
            messages=[dict(role="system", content="trusted"), dict(role="user", content=json.dumps(c))]
        )

    request = packet(ctx)
    before += units(request)
    raw_tokens += len(encoder.encode(json.dumps(request)))
    baseline += units(packet(manager.fit(ctx, 250000)))
    metrics = guard(request, "bench", 4096)
    after += metrics["active"]
    active_tokens += len(encoder.encode(json.dumps(request)))
    assert metrics["active"] + metrics["reserved"] + metrics["overhead"] <= 250000
    assert str(i) == json.loads(request["messages"][1]["content"])["steps"][0]["observation_id"]
print(
    dict(
        input_bytes=before,
        legacy_bytes=baseline,
        new_bytes=after,
        raw_tokens=raw_tokens,
        active_tokens=active_tokens,
    )
)
