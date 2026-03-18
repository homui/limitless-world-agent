from __future__ import annotations

from app.services.skills.event_retrieval import EventRetrievalSkill
from app.services.skills.event_selector import EventNodeSelectionSkill
from app.services.skills.group_channel import GroupChannelDecisionSkill
from app.services.skills.npc_deliberation import NpcDeliberationSkill
from app.services.skills.npc_private_chat import NpcPrivateChatSkill
from app.services.skills.player_identity import PlayerIdentityGenerationSkill
from app.services.skills.power_system import PowerSystemJudgementSkill
from app.services.skills.base import BaseAgentSkill


class RuntimeSkillHub:
    def __init__(self) -> None:
        self.event_retrieval = EventRetrievalSkill()
        self.power_system = PowerSystemJudgementSkill()
        self.npc_private_chat = NpcPrivateChatSkill()
        self.npc_deliberation = NpcDeliberationSkill()
        self.group_channel = GroupChannelDecisionSkill()
        self.player_identity = PlayerIdentityGenerationSkill()
        self.event_selector = EventNodeSelectionSkill()
        self.registry: dict[str, BaseAgentSkill] = {
            self.event_retrieval.name: self.event_retrieval,
            self.power_system.name: self.power_system,
            self.npc_private_chat.name: self.npc_private_chat,
            self.npc_deliberation.name: self.npc_deliberation,
            self.group_channel.name: self.group_channel,
            self.player_identity.name: self.player_identity,
            self.event_selector.name: self.event_selector,
        }

    def get(self, name: str) -> BaseAgentSkill:
        return self.registry[name]


runtime_skill_hub = RuntimeSkillHub()
