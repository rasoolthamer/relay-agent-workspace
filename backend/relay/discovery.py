"""A schema cache never conveys permission. Recheck the caller's current scope."""

from dataclasses import dataclass

from .store import fingerprint
from .tools import LOCAL, ToolError

ALIASES = {
    "web_search": "web.search",
    "search_web": "web.search",
    "google_search": "web.search",
    "web.extract": "mcp.nexus.web_extract",
    "web.open": "mcp.nexus.web_extract",
    "web.map": "mcp.nexus.web_map",
    "web.research": "mcp.nexus.deep_research",
    "web.retrieve": "mcp.nexus.get_research_status",
}


def canonical(name, catalog):
    if name in catalog:
        return name
    target = ALIASES.get(name, name)
    if target in catalog:
        return target
    if name == "web_search" and "mcp.nexus.web_search" in catalog:
        return "mcp.nexus.web_search"
    matches = [k for k in catalog if k.startswith("mcp.") and k.replace(".", "_") == name]
    if len(matches) == 1:
        return matches[0]
    raise ToolError("Requested tool is outside the run's authorized scope")


@dataclass(frozen=True)
class Discovery:
    name: str
    definition: dict
    cached: bool


def discover(router, owner, catalog, cp, name, *, read_only=False):
    name = canonical(name, catalog)
    if read_only and not router.read_only(owner, name):
        raise ToolError("Read-only scope required")
    cache = cp.setdefault("discoveries", {})
    prior = cache.get(name)
    definition = router.discover(name, owner=owner)
    if name in LOCAL:
        router.validate_schema(definition["schema"])
    cached = prior is not None and fingerprint(prior) == fingerprint(definition)
    cache[name] = definition
    if len(cache) > 16:
        cache.pop(next(k for k in cache if k != name))
    return Discovery(name, definition, cached)


def prune(cp, catalog):
    cp["discoveries"] = {name: v for name, v in cp.get("discoveries", {}).items() if name in catalog}
    if cp.get("selected") not in catalog:
        cp.pop("selected", None)
        cp.pop("definition", None)
