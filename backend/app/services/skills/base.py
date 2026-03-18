from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict


@dataclass(slots=True)
class SkillExecutionContext:
    session: Any | None = None
    knowledge: Any | None = None
    event: Any | None = None
    rag: Any | None = None
    query: str = ""
    message: str = ""
    context_text: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)


class BaseAgentSkill(ABC):
    name: str = "base_skill"
    description: str = ""

    @abstractmethod
    async def run(self, ctx: SkillExecutionContext, **kwargs: Any) -> Any:
        raise NotImplementedError

    def build_prompt(self, ctx: SkillExecutionContext, **kwargs: Any) -> str:
        return ""
