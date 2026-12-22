"""Evidence identifiers establish provenance, not semantic entailment."""

import re
from urllib.parse import urlsplit

from .db import now
from .privacy import sanitize
from .search_quality import identity, keywords


def collect(cp, tool, outcome, prompt="", invocation_id=None):
    if not isinstance(outcome, dict):
        return []
    if tool in {"web.search", "models.search"}:
        rows = outcome.get("results")
    elif tool in {"mcp.nexus.web_search", "mcp.nexus.web_extract", "mcp.nexus.get_research_status"}:
        data = outcome.get("structured_content")
        if not isinstance(data, dict):
            return []
        if tool.endswith("get_research_status"):
            data = data.get("result")
            if not isinstance(data, dict):
                return []
        rows = [data] if tool.endswith("extract") else data.get("sources")
    else:
        return []
    if not isinstance(rows, list):
        return []
    sources = cp.setdefault("evidence", [])
    known = {identity(x["url"]): x for x in sources}
    added = []
    for item in rows[:25]:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str) or len(url) > 2048 or sanitize(url) != url:
            continue
        try:
            link = urlsplit(url)
            if link.scheme not in {"https", "http"} or not link.hostname or link.username is not None:
                continue
            key = identity(url)
        except ValueError:
            continue
        passage = relevant_passage(
            str(item.get("content") or item.get("excerpt") or item.get("snippet") or ""), prompt
        )
        if key in known:
            if tool.endswith("extract") and passage:
                known[key].update(passage=sanitize(passage), extracted=True, extraction_id=invocation_id)
            continue
        if len(sources) >= 30:
            break
        source = sanitize(
            dict(
                id=f"S{len(sources) + 1}",
                url=url,
                title=str(item.get("title") or link.hostname)[:200],
                publisher=link.hostname,
                tool=tool,
                invocation_id=invocation_id,
                published=str(item.get("published") or "")[:50],
                retrieved=now(),
                passage=passage,
                extracted=bool(passage and tool.endswith("extract")),
            )
        )
        sources.append(source)
        known[key] = source
        added.append({k: v for k, v in source.items() if k != "passage"})
    return added


def verify(cp, answer):
    evidence = cp.get("evidence", [])
    cited = set(re.findall(r"\[(S\d+)\]", answer))
    if {"deep-research", "academic"}.intersection(cp.get("skills", [])) and not evidence:
        return "No research evidence. Search relevant public sources and extract supporting passages."
    if not cited <= {s["id"] for s in evidence}:
        return "Unknown citation. Use only evidence IDs in this run."
    if {"deep-research", "academic"}.intersection(cp.get("skills", [])) and evidence and not cited:
        return "Cite supporting sources using their evidence IDs, for example [S1]."
    if re.search(
        r"\b(?:created|saved|generated) (?:the |a |your )?(?:file|report|slides|presentation|spreadsheet)\b|تم (?:حفظ|إنشاء) (?:الملف|التقرير|العرض)",
        answer,
        re.I,
    ) and not cp.get("artifact_refs"):
        return "No file confirmed. Create it using workspace.artifact or report the limitation."
    return None


def relevant_passage(text, prompt):
    """Take a verbatim window. Keep ordering stable for ties."""
    if not prompt or len(text) <= 420:
        return text[:420]
    terms = keywords(prompt)
    windows = (text[start : start + 420] for start in range(0, len(text), 320))
    return max(windows, key=lambda part: len(terms & keywords(part)), default="")


def research_notes(prompt, evidence):
    topics = keywords(prompt)
    scored = []
    by_metric = {}
    for source in evidence:
        passage = source["passage"]
        matches = topics & keywords(source["title"] + " " + passage)
        scored.append((len(matches), source["extracted"], source["id"]))
        for name, value in re.findall(r"\b([\w-]{3,32})\s*[:=]\s*(\d+(?:\.\d+)?%?)", passage):
            by_metric.setdefault(name.casefold(), {}).setdefault(value, []).append(source["id"])
    issues = []
    if not any(row[1] for row in scored):
        issues.append("No extracted passages")
    if len({s["publisher"] for s in evidence if s["extracted"]}) < 2:
        issues.append("Fewer than two extracted source hosts")
    if topics and not any(row[0] for row in scored):
        issues.append("No topical overlap. Refine the search or report the gap.")
    return dict(
        ranking=[r[2] for r in sorted(scored, reverse=True)],
        possible_conflicts=[name for name, values in by_metric.items() if len(values) > 1][:8],
        gaps=issues,
    )


def link_claims(cp, answer):
    # These are model-attributed claims. They have not been independently fact checked.
    for source in cp.get("evidence", []):
        source["attributed_claims"] = [
            sanitize(line[:500]) for line in answer.splitlines() if f"[{source['id']}]" in line
        ][:3]
