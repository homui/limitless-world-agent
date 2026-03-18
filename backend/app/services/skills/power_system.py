from __future__ import annotations

import re
from typing import Callable, List, Sequence, Tuple

from app.models.schemas import CharacterCard, EventTemplate, NovelKnowledge
from app.services.skills.base import BaseAgentSkill, SkillExecutionContext

SEQUENCE_RE = re.compile(r"序列\s*([0-9]+)")


class PowerSystemJudgementSkill(BaseAgentSkill):
    name = "power_system_judgement"
    description = "Resolve canonical level, equipment, and resources using the novel power system."

    def judge_level(
        self,
        knowledge: NovelKnowledge,
        event: EventTemplate,
        *,
        level_candidates: Sequence[str],
        normalize_level: Callable[[NovelKnowledge, str], str],
        related_characters: Sequence[CharacterCard],
        realm_rank_lookup: Callable[[NovelKnowledge], tuple[dict[str, int], list[str]]],
        is_lotm_world: Callable[[NovelKnowledge], bool],
        lotm_default_level_for_stage: Callable[[str], str],
        canonical_stage: Callable[[str], str],
    ) -> str:
        rank_map, ordered = realm_rank_lookup(knowledge)
        normalized_candidates = [normalize_level(knowledge, item) for item in level_candidates if item]
        normalized_candidates = [item for item in normalized_candidates if item]
        if is_lotm_world(knowledge):
            seq_candidates = [item for item in normalized_candidates if SEQUENCE_RE.search(item)]
            if seq_candidates:
                seq_candidates.sort(key=lambda item: int(SEQUENCE_RE.search(item).group(1)))
                return seq_candidates[min(len(seq_candidates) - 1, len(seq_candidates) // 2)]
            return lotm_default_level_for_stage(event.stage)
        if event.recommended_power:
            picked = normalize_level(knowledge, event.recommended_power)
            if picked:
                return picked
        related = [normalize_level(knowledge, card.canonical_power or card.level) for card in related_characters]
        related = [item for item in related if item]
        if related:
            return related[min(len(related) - 1, len(related) // 2)]
        if normalized_candidates:
            return normalized_candidates[0]
        if ordered:
            stage = canonical_stage(event.stage)
            if stage == "early":
                return ordered[min(len(ordered) - 1, 1)]
            if stage == "late":
                return ordered[max(0, len(ordered) - 2)]
            return ordered[min(len(ordered) - 1, max(0, len(ordered) // 2))]
        return "未知境界"

    def pick_equipment(
        self,
        knowledge: NovelKnowledge,
        *,
        normalized_level: str,
        related_characters: Sequence[CharacterCard],
        context_hits: Callable[[Sequence[str], str], List[str]],
        context_text: str,
        is_lotm_world: Callable[[NovelKnowledge], bool],
    ) -> Tuple[List[str], List[str]]:
        allowed = list(knowledge.power_system.allowed_common_weapons_by_realm.get(normalized_level, []))
        signature = [item for card in related_characters for item in card.signature_items]
        weapons_pool = context_hits(allowed + knowledge.power_system.common_weapons + signature, context_text)
        if not weapons_pool:
            weapons_pool = allowed or knowledge.power_system.common_weapons[:]
        resources_pool = context_hits(knowledge.power_system.special_resources + knowledge.power_system.resource_types + signature, context_text)
        if not resources_pool:
            resources_pool = knowledge.power_system.special_resources[:] or knowledge.power_system.resource_types[:]
        if not weapons_pool and is_lotm_world(knowledge):
            weapons_pool = ["左轮手枪", "仪式匕首", "封印物"]
        elif not weapons_pool:
            weapons_pool = ["常规武器"]
        if not resources_pool and is_lotm_world(knowledge):
            resources_pool = ["灵性材料", "符咒", "封印物"]
        elif not resources_pool:
            resources_pool = ["常规资源"]
        return list(dict.fromkeys(weapons_pool))[:2], list(dict.fromkeys(resources_pool))[:2]

    async def run(self, ctx: SkillExecutionContext, **kwargs):
        knowledge: NovelKnowledge = kwargs.get("knowledge") or ctx.knowledge
        event: EventTemplate = kwargs.get("event") or ctx.event
        level = self.judge_level(
            knowledge,
            event,
            level_candidates=kwargs["level_candidates"],
            normalize_level=kwargs["normalize_level"],
            related_characters=kwargs["related_characters"],
            realm_rank_lookup=kwargs["realm_rank_lookup"],
            is_lotm_world=kwargs["is_lotm_world"],
            lotm_default_level_for_stage=kwargs["lotm_default_level_for_stage"],
            canonical_stage=kwargs["canonical_stage"],
        )
        weapons, artifacts = self.pick_equipment(
            knowledge,
            normalized_level=level,
            related_characters=kwargs["related_characters"],
            context_hits=kwargs["context_hits"],
            context_text=kwargs.get("context_text", ctx.context_text),
            is_lotm_world=kwargs["is_lotm_world"],
        )
        return {"level": level, "weapons": weapons, "artifacts": artifacts}
