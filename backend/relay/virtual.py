"""Conservative UTF-8 estimates for byte-fallback models."""

import json
import os
import re
import time

from .tools import ToolError


def units(v):
    return len(json.dumps(v, ensure_ascii=False, separators=(",", ":")).encode())


def terms(s):
    words = set(re.findall(r"\w+", str(s).lower()))
    for group in (
        "code programming python",
        "error failure bug",
        "research evidence search",
        "remember recall memory",
    ):
        if words.intersection(group.split()):
            words.add(group)
    return words


def rank(prompt, items, budget):
    q = terms(prompt)

    def score(pair):
        i, v = pair
        t = terms(v)
        return len(t & q) / max(1, len(t)) ** 0.5 + 0.1 * i / len(items)

    result = []
    for _, x in sorted(enumerate(items), key=score, reverse=True):
        if units([*result, x]) <= budget:
            result.append(x)
    return result


def guard(payload, model, output, force=False):
    start = time.perf_counter()
    windows = json.loads(os.getenv("RELAY_CONTEXT_WINDOWS", "{}"))
    window = int(windows.get(model, windows.get("*", 32768)))
    reserve = int(os.getenv("RELAY_CONTEXT_OVERHEAD", "1024"))
    a, b, c = json.loads(os.getenv("RELAY_CONTEXT_THRESHOLDS", "[0.6,0.75,0.85]"))
    if not 0 < a < b < c < 1 or reserve < 256 or output <= 0 or window <= reserve + output:
        raise ToolError("Invalid context policy or insufficient capacity")
    before = units(payload)
    # Optional offline rank file. Never send prompts to a token counting service.
    tokenizer = json.loads(os.getenv("RELAY_TOKENIZER_FILES", "{}")).get(model)
    stage = 3 if force else sum((before + reserve + output) / window >= x for x in (a, b, c))
    messages = payload["messages"]
    view = None
    if len(messages) == 2 and messages[-1]["role"] == "user":
        try:
            view = json.loads(messages[-1]["content"])
        except (TypeError, ValueError):
            pass
    current = before
    while stage and isinstance(view, dict):
        if "memories" in view:
            view["memories"] = rank(view.get("prompt", ""), view["memories"], 1200 // stage)
        if "recent_turns" in view:
            view["recent_turns"] = view["recent_turns"][-3:] if stage == 1 else view["recent_turns"][-1:]
        if stage >= 2:
            for s in view.get("steps", [])[:-1]:
                if s.get("observation_id"):
                    s.pop("result", None)
            if isinstance(view.get("tools"), dict):
                view["tools"] = dict.fromkeys(view["tools"], "")
        if stage == 3:
            for s in view.get("evidence", []):
                s.pop("passage", None)
            view.pop("memories", None)
            view.pop("recent_turns", None)
        prev = messages[-1]["content"]
        messages[-1]["content"] = json.dumps(view, ensure_ascii=False, separators=(",", ":"))
        if units(payload) >= current:
            messages[-1]["content"] = prev
        current = units(payload)
        if current + reserve + output <= window or stage == 3:
            break
        stage += 1
    if current + reserve + output > window or (force and current >= before):
        raise ToolError("Context limit reached. Split the task to preserve mandatory instructions.")
    measured = None
    if tokenizer:
        from tokenizers import Tokenizer

        encoder = Tokenizer.from_file(tokenizer)
        encoder.no_truncation()
        encoder.no_padding()
        measured = len(encoder.encode(json.dumps(payload, ensure_ascii=False, separators=(",", ":"))).ids)
        if measured + reserve + output > window:
            raise ToolError("Tokenizer reports insufficient context capacity")
    return dict(
        measured=measured,
        window=window,
        active=current,
        reserved=output,
        overhead=reserve,
        utilization=round(100 * (current + reserve + output) / window, 2),
        stage=stage,
        saved=before - current,
        latency_ms=round((time.perf_counter() - start) * 1000, 2),
    )
