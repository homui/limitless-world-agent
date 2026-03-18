from __future__ import annotations

import random
from typing import Callable

from app.models.schemas import EventTemplate, GameNode, NovelKnowledge
from app.services.skills.base import BaseAgentSkill, SkillExecutionContext


class EventNodeSelectionSkill(BaseAgentSkill):
    name = "event_node_selection"
    description = "Select a playable event and node anchor from the current novel knowledge."

    def select(
        self,
        knowledge: NovelKnowledge,
        *,
        node_weight_fn: Callable[[GameNode], int],
        event_from_node_fn: Callable[[NovelKnowledge, GameNode], EventTemplate | None],
    ) -> tuple[EventTemplate, dict]:
        event_lookup = {item.event_id: item for item in knowledge.event_templates}
        candidates = [node for node in knowledge.game_nodes if (node.active_npcs or node.recommended_actions or node.player_objective)]
        if not candidates:
            if not knowledge.event_templates:
                raise ValueError(f"No playable nodes or events available for novel {knowledge.novel_id}")
            event = max(
                knowledge.event_templates,
                key=lambda item: (int(getattr(item, "importance_score", 0) or 0), len(getattr(item, "source_chunk_ids", []) or [])),
            )
            return event, {
                "stage": event.stage,
                "chapter_range": getattr(event, "chapter_range", ""),
                "anchor_chunk_id": (getattr(event, "source_chunk_ids", []) or [""])[0],
                "source_chunk_ids": list(getattr(event, "source_chunk_ids", []) or []),
                "selection_mode": "event_template_only",
                "node_id": "",
                "node_title": event.name,
                "recommended_actions": list(getattr(event, "suggested_opening_actions", []) or []),
                "public_channel_context": list(getattr(event, "public_channel_seed", []) or []),
                "player_objective": getattr(event, "immediate_goal", ""),
                "survival_goal": getattr(event, "survival_goal", ""),
            }

        def _score(node: GameNode) -> int:
            event = event_lookup.get(node.event_id)
            base = max(1, int(node_weight_fn(node)))
            importance = int(getattr(node, "importance_score", 0) or 0)
            if event is not None:
                importance = max(importance, int(getattr(event, "importance_score", 0) or 0))
            chunk_bonus = min(20, len(getattr(node, "source_chunk_ids", []) or []) * 4)
            npc_bonus = min(12, len(getattr(node, "active_npcs", []) or []) * 2)
            objective_bonus = 10 if getattr(node, "player_objective", "") else 0
            return max(1, base + importance + chunk_bonus + npc_bonus + objective_bonus)

        candidates.sort(key=_score, reverse=True)
        shortlisted = candidates[: min(len(candidates), 8)]
        weights = [_score(node) for node in shortlisted]
        selected_node = random.choices(shortlisted, weights=weights, k=1)[0]
        event = event_from_node_fn(knowledge, selected_node)
        if event is None:
            raise ValueError(f"Node {getattr(selected_node, 'node_id', '')} cannot resolve to an event in {knowledge.novel_id}")

        return event, {
            "stage": getattr(selected_node, "story_stage", "") or event.stage,
            "chapter_range": getattr(selected_node, "chapter_range", "") or getattr(event, "chapter_range", ""),
            "anchor_chunk_id": (getattr(selected_node, "source_chunk_ids", []) or [""])[0],
            "source_chunk_ids": list(getattr(selected_node, "source_chunk_ids", []) or []),
            "selection_mode": "game_node_skill",
            "node_id": getattr(selected_node, "node_id", ""),
            "node_title": getattr(selected_node, "title", ""),
            "recommended_actions": list(getattr(selected_node, "recommended_actions", []) or []),
            "public_channel_context": list(getattr(selected_node, "public_channel_context", []) or []),
            "player_objective": getattr(selected_node, "player_objective", ""),
            "survival_goal": getattr(selected_node, "survival_goal", ""),
        }

    async def run(self, ctx: SkillExecutionContext, **kwargs):
        knowledge: NovelKnowledge = kwargs.get("knowledge") or ctx.knowledge
        return self.select(
            knowledge,
            node_weight_fn=kwargs["node_weight_fn"],
            event_from_node_fn=kwargs["event_from_node_fn"],
        )
