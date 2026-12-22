"""Operator restrictions intersect with workspace and task authorization."""

import os

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .skills import REGISTRY
from .tools import ToolError


class AgentProfile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str = Field(default="Relay", min_length=1, max_length=60)
    instructions: str = Field(default="", max_length=2000)
    tools: frozenset[str] | None = None
    skills: frozenset[str] | None = None
    models: frozenset[str] | None = None
    memory: bool = True
    parallel: bool = True
    delegation: bool = True
    token_limit: int | None = Field(default=None, gt=0)
    read_only: bool = False

    @model_validator(mode="after")
    def validate_skills(self):
        if self.skills and not self.skills <= {s.name for s in REGISTRY}:
            raise ValueError("Unknown skill")
        return self

    @classmethod
    def from_env(cls):
        return cls.model_validate_json(os.getenv("RELAY_AGENT_PROFILE", "{}"))

    def restrict(self, catalog, router, owner):
        return {
            k: v
            for k, v in catalog.items()
            if (self.tools is None or k in self.tools) and (not self.read_only or router.read_only(owner, k))
        }

    def check_model(self, name):
        if self.models is not None and name not in self.models:
            raise ToolError("Model unavailable for this agent")

    def check_group(self, kind):
        if not self.parallel or (kind == "delegate" and not self.delegation):
            raise ToolError("Parallel strategy unavailable for this agent")
