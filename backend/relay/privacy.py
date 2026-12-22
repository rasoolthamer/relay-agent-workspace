"""Conservative filtering at storage, event and model boundaries."""

import re

SECRET = re.compile(
    r"(?i)(?:\b(?:password|api[ _-]?key|bearer|secret|access[ _-]?token|authorization|client_secret)"
    r"[\s\"']*(?:[:=]\s*| +)[\"']?[^\s,;\"']+|"
    r"\b(?:sk-|AIza|ghp_|AQ\.|GOCSPX-|ck_|ak_|eyJ)[a-zA-Z0-9_./+=-]{12,})"
)
PRIVATE_KEY = re.compile(
    r"(?i)^(?:password|token|secret|authorization|access_token|api_key|client_secret|cookie)$"
)


def sanitize(value):
    if isinstance(value, str):
        return SECRET.sub("[redacted]", value)
    if isinstance(value, dict):
        return {k: "[redacted]" if PRIVATE_KEY.match(k) else sanitize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize(item) for item in value]
    return value
