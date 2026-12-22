"""Server-owned chat routes. A model ID never supplies a host or a credential."""

import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Lock

import httpx

from .tools import ToolError

GOOGLE_BASE = "https://generativelanguage.googleapis.com/v1beta/openai"
# Preserve IDs already used by checkpoints, the model picker and usage counters.
ORCA_MODELS = (
    "deepseek/deepseek-v4.1-flash-free",
    "deepseek/deepseek-v4-flash-free",
    "deepseek/deepseek-v4.1-flash",
    "deepseek/deepseek-v4-flash",
    "deepseek/deepseek-v4-pro",
)


@dataclass(frozen=True)
class Provider:
    label: str
    key_env: str
    base: str
    url: str
    note: str
    models: tuple[str, ...] = ()
    tier: str = "quota"


PROVIDERS = {
    "ollama": Provider(
        "Ollama",
        "",
        "http://127.0.0.1:11434/v1",
        "https://ollama.com/download",
        "Installed models only. Uses this computer’s memory and CPU or GPU.",
        tier="local",
    ),
    "kilo": Provider(
        "Kilo Gateway",
        "",
        "https://ai-gateway.kilo.ai/api/v1",
        "https://kilo.ai/docs/gateway/authentication",
        "No key needed. Upstream providers may log prompts or train on them. Use only for non-sensitive tasks.",
        ("kilo-auto/free",),
        "free",
    ),
    "orca": Provider(
        "OrcaRouter",
        "ORCAROUTER_API_KEY",
        "https://api.orcarouter.ai/v1",
        "https://www.orcarouter.ai/offers",
        "Free routes require an eligible account and spare capacity. Paid options stay separate.",
        ORCA_MODELS,
        "free",
    ),
    "openrouter": Provider(
        "OpenRouter",
        "OPENROUTER_API_KEY",
        "https://openrouter.ai/api/v1",
        "https://openrouter.ai/settings/keys",
        "Only free chat routes. The free router chooses a provider per request.",
        ("openrouter/free",),
        "free",
    ),
    "zai": Provider(
        "Z.AI",
        "ZAI_API_KEY",
        "https://api.z.ai/api/paas/v4",
        "https://z.ai/manage-apikey/apikey-list",
        "Free Flash variants only.",
        ("glm-4.7-flash", "glm-4.5-flash", "glm-4.6v-flash"),
        "free",
    ),
    "groq": Provider(
        "Groq",
        "GROQ_API_KEY",
        "https://api.groq.com/openai/v1",
        "https://console.groq.com/keys",
        "Free plan limits differ by model.",
        ("openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b"),
    ),
    "mistral": Provider(
        "Mistral",
        "MISTRAL_API_KEY",
        "https://api.mistral.ai/openai/v1",
        "https://console.mistral.ai/api-keys",
        "Use a Free mode workspace for prototyping.",
        ("mistral-small-latest", "mistral-medium-latest", "mistral-large-latest"),
    ),
    "cloudflare": Provider(
        "Cloudflare Workers AI",
        "CLOUDFLARE_API_TOKEN",
        "https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1",
        "https://dash.cloudflare.com/",
        "Also set CLOUDFLARE_ACCOUNT_ID. Daily Neurons are shared across models.",
        tuple(
            "@cf/" + name
            for name in (
                "meta/llama-3.2-1b-instruct",
                "meta/llama-3.2-3b-instruct",
                "meta/llama-3.1-8b-instruct-fp8-fast",
                "meta/llama-3.2-11b-vision-instruct",
                "meta/llama-3.1-70b-instruct-fp8-fast",
                "meta/llama-3.3-70b-instruct-fp8-fast",
                "deepseek-ai/deepseek-r1-distill-qwen-32b",
                "mistral/mistral-7b-instruct-v0.1",
                "mistralai/mistral-small-3.1-24b-instruct",
                "meta/llama-3.1-8b-instruct",
                "meta/llama-3.1-8b-instruct-fp8",
                "meta/llama-3.1-8b-instruct-awq",
                "meta/llama-3-8b-instruct",
                "meta/llama-2-7b-chat-fp16",
                "meta/llama-4-scout-17b-16e-instruct",
                "google/gemma-3-12b-it",
                "qwen/qwq-32b",
                "qwen/qwen2.5-coder-32b-instruct",
                "qwen/qwen3-30b-a3b-fp8",
                "qwen/qwen3.8-27b",
                "aisingapore/gemma-sea-lion-v4-27b-it",
                "ibm-granite/granite-4.0-h-micro",
                "zai-org/glm-4.7-flash",
                "nvidia/nemotron-3-120b-a12b",
            )
        ),
    ),
    "cohere": Provider(
        "Cohere",
        "COHERE_API_KEY",
        "https://api.cohere.ai/compatibility/v1",
        "https://dashboard.cohere.com/api-keys",
        "Use a trial key. Production keys can incur charges.",
        ("command-a-plus-05-2026", "command-a-reasoning-08-2025", "command-a-03-2025"),
    ),
    "nvidia": Provider(
        "NVIDIA NIM",
        "NVIDIA_API_KEY",
        "https://integrate.api.nvidia.com/v1",
        "https://build.nvidia.com/",
        "Developer program access for prototyping. Availability varies.",
        ("nvidia/nemotron-3-ultra-550b-a55b", "z-ai/glm-5.3-flash", "qwen/qwen4-35b-a3b"),
    ),
    "vercel": Provider(
        "Vercel AI Gateway",
        "AI_GATEWAY_API_KEY",
        "https://ai-gateway.vercel.sh/v1",
        "https://vercel.com/ai-gateway",
        "Zero input and output price at discovery. Account limits apply.",
        tier="free",
    ),
    "cerebras": Provider(
        "Cerebras",
        "CEREBRAS_API_KEY",
        "https://api.cerebras.ai/v1",
        "https://cloud.cerebras.ai/",
        "Trial credit only. Requires a verified payment method and expires after 30 days.",
        ("gpt-oss-120b", "qwen-3.8-27b"),
        "trial",
    ),
}

_CACHE: dict[str, tuple[float, list[str], bool]] = {}
_LOCKS = {name: Lock() for name in PROVIDERS}


def configured(name):
    if name == "kilo":
        return True
    if name == "ollama":
        return os.getenv("RELAY_LOCAL_OLLAMA") == "1"
    if name == "cloudflare" and not re.fullmatch("[0-9a-fA-F]{32}", os.getenv("CLOUDFLARE_ACCOUNT_ID", "")):
        return False
    return bool(os.getenv(PROVIDERS[name].key_env, "").strip())


def zero_price(pricing, fields):
    return all(re.fullmatch(r"0(?:\.0+)?", str(pricing.get(field, ""))) for field in fields)


def eligible(name, row):
    model = row["id"]
    price = row.get("pricing") or {}
    if name in {"openrouter", "kilo"}:
        arch = row.get("architecture", {})
        return (
            (
                model.endswith(":free")
                or model == "openrouter/free"
                or (name == "kilo" and (model == "kilo-auto/free" or model.endswith("-free")))
            )
            and zero_price(price, ("prompt", "completion"))
            and ("request" not in price or zero_price(price, ("request",)))
            and "text" in arch.get("input_modalities", [])
            and "text" in arch.get("output_modalities", [])
            and not model.startswith("scaledown/")
        )
    if name == "orca":
        if model == "orcarouter/free":
            return True
        return (
            model.endswith("-free")
            and "openai" in row.get("supported_endpoint_types", [])
            and "chat_completions" in row.get("endpoint_capabilities", ["chat_completions"])
            and (
                zero_price(price, ("prompt", "completion"))
                or ("prompt" not in price and "completion" not in price and zero_price(price, ("request",)))
            )
        )
    if name == "vercel":
        return (
            row.get("type") == "language"
            and zero_price(price, ("input", "output"))
            and "structured-output" in row.get("tags", [])
            and not row.get("deprecated_at")
        )
    if name == "nvidia":
        return model.startswith(
            (
                "nvidia/nemotron-3",
                "google/gemma-",
                "minimaxai/",
                "z-ai/glm-",
                "qwen/qwen",
                "deepseek-ai/deepseek-",
                "moonshotai/kimi-",
                "poolside/laguna-",
                "stepfun-ai/step-",
                "meta/llama-",
                "thinkingmachines/inkling-",
            )
        ) and not any(part in model for part in ("embed", "decision", "guard", "safety"))
    if name == "mistral":
        return row.get("capabilities", {}).get("completion_chat") is True and not row.get("deprecation")
    if name == "ollama":
        return (
            not row.get("remote_host")
            and not row.get("remote_model")
            and "cloud" not in model.lower()
            and "completion" in row.get("capabilities", ["completion"])
            and "embed" not in model.lower()
        )
    return model in PROVIDERS[name].models


def discover(name):
    p = PROVIDERS[name]
    if name == "ollama":
        if not configured(name):
            return ()
        response = httpx.get("http://127.0.0.1:11434/api/tags", timeout=1.5, trust_env=False)
        response.raise_for_status()
        rows = [dict(x, id=x["name"]) for x in response.json()["models"]]
    else:
        headers = {}
        base = p.base
        if name in {"mistral", "groq"}:
            if not configured(name):
                return p.models
            headers["Authorization"] = "Bearer " + os.environ[p.key_env]
            if name == "mistral":
                base = "https://api.mistral.ai/v1"
        elif name not in {"kilo", "openrouter", "orca", "nvidia", "vercel"}:
            return p.models
        response = httpx.get(base + "/models", headers=headers, timeout=5, follow_redirects=False)
        response.raise_for_status()
        rows = response.json()["data"]
    ids = {
        x["id"]
        for x in rows
        if re.fullmatch(r"[@~a-zA-Z0-9_./:-]{1,140}", x["id"]) and "::" not in x["id"] and eligible(name, x)
    }
    if name == "orca":
        ids.update(ORCA_MODELS[2:])  # Retain only the previously supported paid options.
    return tuple(sorted(ids))


def listing(name):
    # Cache only identifiers. Independent API and worker processes validate the same allowlist.
    with _LOCKS[name]:
        stamp = time.monotonic()
        expires, previous, ok = _CACHE.get(name, (0, (), False))
        if stamp < expires:
            return previous, ok
        try:
            ids = discover(name)
            ok = True
        except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError):
            ids, ok = PROVIDERS[name].models, False
        _CACHE[name] = (stamp + (300 if ok and name != "ollama" else 20), ids, ok)
        return ids, ok


def external_group(name):
    p = PROVIDERS[name]
    ids, ok = listing(name)
    ready = configured(name)
    status = "Key configured" if ready else "Key required"
    if name == "ollama":
        ready = ready and ok and bool(ids)
        status = "Installed" if ready else "Offline or no local models"
    elif name == "kilo":
        status = "No key needed" if ok else "Catalog offline"
    elif not ok:
        status += " · Catalog offline"
    models = []
    for raw in sorted(ids, key=lambda item: item in ORCA_MODELS[2:]):
        legacy = name == "orca" and raw in ORCA_MODELS
        tier = "paid" if legacy and raw in ORCA_MODELS[2:] else p.tier
        label = raw.removeprefix("@cf/").replace("deepseek/deepseek-", "DeepSeek ")
        models.append(
            {
                "id": raw if legacy else name + "::" + raw,
                "label": label.removesuffix("-free").removesuffix(":free"),
                "tier": tier,
                "available": ready,
            }
        )
    return dict(
        id=name,
        label=p.label,
        url=p.url,
        key_env=p.key_env,
        configured=ready,
        status=status,
        note=p.note,
        models=models,
    )


def groups():
    with ThreadPoolExecutor(max_workers=6) as pool:
        return list(pool.map(external_group, PROVIDERS))


def split_id(identifier):
    if identifier in ORCA_MODELS:
        return "orca", identifier
    if "::" in identifier:
        return identifier.split("::", 1)
    return None, identifier


def zero_token_cost(identifier):
    if not identifier:
        return False
    name, raw = split_id(identifier)
    return (
        name in PROVIDERS
        and PROVIDERS[name].tier in {"free", "local"}
        and not (name == "orca" and raw in ORCA_MODELS[2:])
    )


def resolve(identifier):
    name, raw = split_id(identifier)
    if name not in PROVIDERS or not configured(name) or raw not in listing(name)[0]:
        raise ToolError("This model is unavailable. Refresh the model list or check the provider settings.")
    if name == "orca" and raw in ORCA_MODELS and identifier != raw:
        raise ToolError("Invalid model identifier")
    p = PROVIDERS[name]
    base = p.base.format(account=os.getenv("CLOUDFLARE_ACCOUNT_ID", ""))
    key = os.environ[p.key_env] if p.key_env else ""
    return name, raw, base, key
