from __future__ import annotations

import json
import random
from typing import Awaitable, Callable, Sequence

from app.models.schemas import EventTemplate, NovelKnowledge, PlayerState
from app.services.llm_client import llm_client
from app.services.skills.base import BaseAgentSkill, SkillExecutionContext
from app.services.skills.common import dedupe_keep_order, extract_json


def _related_cards_for_event(knowledge: NovelKnowledge, event: EventTemplate) -> list:
    lookup = {}
    for card in knowledge.characters:
        for key in [card.name, *card.aliases]:
            if key:
                lookup.setdefault(str(key).strip().lower(), card)
    result = []
    names = dedupe_keep_order(list(event.involved_characters) + list(event.spawn_npcs), limit=8)
    for name in names:
        card = lookup.get(str(name).strip().lower())
        if card and card not in result:
            result.append(card)
    return result


def _event_excerpt(knowledge: NovelKnowledge, event: EventTemplate) -> str:
    if not event.source_chunk_ids:
        return ""
    chunk_map = {chunk.chunk_id: chunk for chunk in knowledge.rag_chunks}
    parts: list[str] = []
    for chunk_id in event.source_chunk_ids[:5]:
        chunk = chunk_map.get(chunk_id)
        if not chunk:
            continue
        text = (chunk.raw_excerpt or chunk.text or "").strip()
        if text:
            parts.append(text[:520])
    return "\n\n".join(parts)[:2200]


def _allowed_equipment(
    knowledge: NovelKnowledge,
    related_cards: Sequence,
    fallback_weapons: Sequence[str],
    fallback_artifacts: Sequence[str],
) -> tuple[list[str], list[str]]:
    public_weapons = [item for item in knowledge.power_system.common_weapons if item]
    public_resources = [
        item
        for item in list(knowledge.power_system.special_resources) + list(knowledge.power_system.resource_types)
        if item
    ]
    related_items = [item for card in related_cards for item in getattr(card, "signature_items", []) if item]
    allowed_weapons = dedupe_keep_order(list(fallback_weapons) + public_weapons + related_items, limit=24)
    allowed_artifacts = dedupe_keep_order(list(fallback_artifacts) + public_resources + related_items, limit=24)
    return allowed_weapons, allowed_artifacts


def _validate_level(knowledge: NovelKnowledge, value: str, fallback: str) -> str:
    candidate = str(value or "").strip()
    if not candidate:
        return fallback
    realm_order = [item for item in knowledge.power_system.realm_order if item]
    if candidate in realm_order:
        return candidate
    for realm in realm_order:
        if realm and candidate and (realm in candidate or candidate in realm):
            return realm
    return fallback


def _filter_equipment(
    items: Sequence[str],
    allowed: Sequence[str],
    fallback: Sequence[str],
    *,
    limit: int = 2,
) -> list[str]:
    allowed_set = {str(item).strip() for item in allowed if str(item).strip()}
    picked = [str(item).strip() for item in items if str(item).strip() in allowed_set]
    if not picked:
        picked = [str(item).strip() for item in fallback if str(item).strip()]
    return dedupe_keep_order(picked, limit=limit)


class PlayerIdentityGenerationSkill(BaseAgentSkill):
    name = "player_identity_generation"
    description = "Generate a player identity, canonical level, and event-consistent starting gear."

    async def generate(
        self,
        knowledge: NovelKnowledge,
        event: EventTemplate,
        *,
        name_generator: Callable[[NovelKnowledge, EventTemplate, str, str], Awaitable[str]],
        level_picker: Callable[[NovelKnowledge, EventTemplate], str],
        equipment_picker: Callable[[NovelKnowledge, str, EventTemplate], tuple[list[str], list[str]]],
        is_lotm_world: Callable[[NovelKnowledge], bool],
        lotm_identity_for_role: Callable[[str, str], str],
        valid_roles: Sequence[str],
    ) -> PlayerState:
        role = random.choice(list(event.entry_roles or [])) if event.entry_roles else (valid_roles[0] if valid_roles else "协力者")
        if role not in valid_roles:
            role = valid_roles[0] if valid_roles else "协力者"

        faction = next((item.name for item in knowledge.factions if item.name), "")
        location = event.related_locations[0] if event.related_locations else (knowledge.locations[0].name if knowledge.locations else "事件现场")
        name = await name_generator(knowledge, event, role, faction)
        identity = lotm_identity_for_role(role, faction) if is_lotm_world(knowledge) else f"{faction + ' / ' if faction else ''}{role}"

        fallback_level = level_picker(knowledge, event)
        fallback_weapons, fallback_artifacts = equipment_picker(knowledge, fallback_level, event)
        level = fallback_level
        weapons = list(fallback_weapons)
        artifacts = list(fallback_artifacts)
        status_summary = (
            f"你已被投放至 {knowledge.title} 的 {location}，并卷入事件“{event.name}”。"
            "你的真实来历尚未暴露，但已经进入关键人物的注意范围。"
        )

        related_cards = _related_cards_for_event(knowledge, event)
        allowed_weapons, allowed_artifacts = _allowed_equipment(
            knowledge,
            related_cards,
            fallback_weapons,
            fallback_artifacts,
        )
        excerpt = _event_excerpt(knowledge, event)
        realm_order = [item for item in knowledge.power_system.realm_order if item]
        path_names = [path.name for path in knowledge.power_system.paths if path.name]

        if llm_client.is_ready():
            related_payload = [
                {
                    "name": card.name,
                    "identity": card.identity,
                    "level": card.level,
                    "canonical_power": card.canonical_power,
                    "signature_items": card.signature_items[:4],
                    "background": (card.detailed_background or "")[:160],
                }
                for card in related_cards[:6]
            ]
            prompt = (
                "You are generating a playable supporting character for a novel-event roleplaying game.\n"
                "Return strict JSON only.\n\n"
                "Goals:\n"
                "1. Create a reliable player identity that fits the current novel and event.\n"
                "2. level must be an official realm or sequence from the world's power system.\n"
                "3. Never use martial soul names, weapon names, professions, resources, abilities, or techniques as level.\n"
                "4. weapons and artifacts must fit the novel background, the current event, and public/common access.\n"
                "5. Avoid directly giving the player a protagonist-exclusive item unless it is clearly common equipment.\n"
                "6. status_summary should sound like in-world narration for the player's current condition.\n\n"
                'JSON schema: {"identity":"","status_summary":"","level":"","weapons":[""],"artifacts":[""]}\n\n'
                f"Novel: {knowledge.title}\n"
                f"Event: {event.name}\n"
                f"Role: {role}\n"
                f"Faction bias: {faction or 'none'}\n"
                f"Location: {location}\n"
                f"Event summary: {event.summary or event.trigger_context or event.name}\n"
                f"Immediate objective: {event.immediate_goal or event.objective_target or event.name}\n"
                f"Power system name: {knowledge.power_system.system_name or 'unknown'}\n"
                f"Official realms: {', '.join(realm_order[:18]) or 'unknown'}\n"
                f"Paths/professions: {', '.join(path_names[:12]) or 'unknown'}\n"
                f"Allowed weapon candidates: {', '.join(allowed_weapons[:18]) or 'unknown'}\n"
                f"Allowed resource candidates: {', '.join(allowed_artifacts[:18]) or 'unknown'}\n"
                f"Nearby character references: {json.dumps(related_payload, ensure_ascii=False)}\n"
                f"Source excerpt: {excerpt or 'none'}\n"
                f"Fallback level: {fallback_level or 'unknown'}\n"
                f"Fallback weapons: {', '.join(fallback_weapons) or 'none'}\n"
                f"Fallback artifacts: {', '.join(fallback_artifacts) or 'none'}"
            )
            raw = await llm_client.generate(
                prompt,
                fallback="",
                max_output_tokens=280,
                timeout_seconds=35,
                temperature=0.72,
                top_p=0.9,
            )
            payload = extract_json(raw) if isinstance(raw, str) else None
            if isinstance(payload, dict):
                level = _validate_level(knowledge, str(payload.get("level", "")).strip(), fallback_level)
                weapons = _filter_equipment(
                    payload.get("weapons", []) if isinstance(payload.get("weapons"), list) else [],
                    allowed_weapons,
                    fallback_weapons,
                )
                artifacts = _filter_equipment(
                    payload.get("artifacts", []) if isinstance(payload.get("artifacts"), list) else [],
                    allowed_artifacts,
                    fallback_artifacts,
                )
                identity = str(payload.get("identity", "")).strip() or identity
                status_summary = str(payload.get("status_summary", "")).strip() or status_summary

        return PlayerState(
            name=name,
            identity=identity,
            status_summary=status_summary,
            hp=100,
            energy=100,
            power_tier="canonical",
            level=level,
            weapons=weapons,
            artifacts=artifacts,
            alive=True,
        )

    async def run(self, ctx: SkillExecutionContext, **kwargs):
        knowledge: NovelKnowledge = kwargs.get("knowledge") or ctx.knowledge
        event: EventTemplate = kwargs.get("event") or ctx.event
        return await self.generate(
            knowledge,
            event,
            name_generator=kwargs["name_generator"],
            level_picker=kwargs["level_picker"],
            equipment_picker=kwargs["equipment_picker"],
            is_lotm_world=kwargs["is_lotm_world"],
            lotm_identity_for_role=kwargs["lotm_identity_for_role"],
            valid_roles=kwargs["valid_roles"],
        )
