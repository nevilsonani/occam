"""The tool contract.

Tools are the only way an investigation can learn anything. They are
deterministic query operators over telemetry -- not actions, not writes, not
code execution. Every one of them answers a question that an engineer would
answer by running a query, and returns a structured result rather than prose.

Three properties the rest of the design leans on:

**The set is fixed and declared.** There is no dynamic tool construction and no
eval. A model that invents a tool name gets an `unknown tool` error, not
execution (ADR-007).

**Results are structured.** Tool output is never spliced into a prompt as a
string. It is a typed object the engine reads fields from, so an attacker who
controls a log line controls *data* the agent sees, never *instructions* it
follows.

**Every call is attributable.** The name, the arguments and a digest of the
result are recorded, which is what makes a citation re-executable and therefore
what makes the hallucination metric mechanical (ADR-004).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from ...domain.telemetry.windows import TimeWindow


class ToolCost(StrEnum):
    """Roughly what a call costs, so the planner can prefer cheap evidence.

    Not a number, because the real cost depends on data volume the planner
    cannot see. Three buckets are enough to express "check the deploy list
    before you scan a million log lines".
    """

    CHEAP = "cheap"
    MODERATE = "moderate"
    EXPENSIVE = "expensive"


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """What a tool is and how to call it.

    `parameters` is JSON Schema, so the same declaration serves three
    consumers: argument validation here, the function-calling schema a hosted
    model needs, and the API documentation. One source avoids the usual drift
    where the documented shape and the enforced shape diverge.
    """

    name: str
    description: str
    parameters: dict[str, Any]
    cost: ToolCost = ToolCost.MODERATE
    required_scope: str = "investigations:run"


@dataclass(slots=True)
class ToolContext:
    """What a tool is allowed to see.

    The tenant id is here rather than in an argument on purpose: a tool cannot
    be asked to read another tenant's data, because the caller does not get to
    specify whose data it is.
    """

    tenant_id: str
    window: TimeWindow
    baseline_window: TimeWindow
    principal_id: str = "system"


@dataclass(slots=True)
class ToolResult:
    """What a tool returns.

    `payload` is the structured answer. `summary` is a one-line rendering for a
    human reading the trajectory -- useful precisely because nobody wants to
    read a thousand-row payload to find out that the tool found nothing.

    `truncated` is load-bearing for honesty: a result that silently dropped
    rows would let the agent conclude "there were only 20 errors" when there
    were 20,000.
    """

    payload: dict[str, Any]
    summary: str
    truncated: bool = False
    row_count: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return self.row_count == 0


class Tool(ABC):
    """One query operator."""

    spec: ToolSpec

    @abstractmethod
    async def execute(self, context: ToolContext, **arguments: Any) -> ToolResult:
        """Run the query. Must not mutate anything."""


class ToolRegistry:
    """The fixed set of tools, and the only way to reach one.

    Lookup by name goes through here so an unknown name is an error rather
    than an attribute access on something an attacker influenced.
    """

    def __init__(self, tools: list[Tool] | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        for tool in tools or []:
            self.register(tool)

    def register(self, tool: Tool) -> None:
        if tool.spec.name in self._tools:
            raise ValueError(f"tool {tool.spec.name!r} is already registered")
        self._tools[tool.spec.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def specs(self) -> list[ToolSpec]:
        return [self._tools[name].spec for name in self.names()]

    def schemas(self) -> list[dict[str, Any]]:
        """Function-calling schemas, for engines that take them."""
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "input_schema": spec.parameters,
            }
            for spec in self.specs()
        ]

    def __len__(self) -> int:
        return len(self._tools)

    def __contains__(self, name: object) -> bool:
        return name in self._tools
