from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence
import threading

from app.models.schemas import (
    BatchSummary,
    CharacterCard,
    CharacterRelation,
    CondensedArtifact,
    EventHistoryEdge,
    EventHistoryGraph,
    EventHistoryNode,
    EventWindow,
    FactionCard,
    GameNode,
    KnowledgeGraphEdge,
    LayeredRagIndex,
    LocationCard,
    NovelKnowledge,
    PowerPathSpec,
    PowerSystemSpec,
    RagChunk,
    RealmLevel,
    SourceMetadata,
    StageSummary,
    TimelineEvent,
    EntityNode,
    WorldSpec,
    WorldGraph,
)
from app.services import preprocess_support as support
from app.services.llm_client import llm_client
from app.services.model_config import model_config_service

legacy = support
DEFAULT_CHAPTERS_PER_CHUNK = support.DEFAULT_CHAPTERS_PER_CHUNK
DEFAULT_MAX_CHARS_PER_CHUNK = support.DEFAULT_MAX_CHARS_PER_CHUNK
DEFAULT_TARGET_WORDS = support.DEFAULT_TARGET_WORDS
DEFAULT_SUMMARY_WORKERS = support.DEFAULT_SUMMARY_WORKERS
ProgressCallback = support.ProgressCallback
ChunkPersistCallback = support.ChunkPersistCallback

read_text_with_fallback = support.read_text_with_fallback
prepare_chunk_bundles = support.prepare_chunk_bundles
build_condensed_artifact = support.build_condensed_artifact
split_novel_into_chapters = support.split_novel_into_chapters
group_chapters_into_chunks = support.group_chapters_into_chunks
summarize_chunk_async = support.summarize_chunk_async_v2
summarize_chunk_sync = support.summarize_chunk_sync_v2
summarize_chunks_threaded = support.summarize_chunks_threaded_v2


CHARACTER_SYNTHESIS_FALLBACK: dict[str, Any] = {"characters": []}


def _chunk_dicts(chunk_summaries: Sequence[Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for item in chunk_summaries:
        if hasattr(item, "model_dump"):
            items.append(item.model_dump())
        elif isinstance(item, dict):
            items.append(item)
    return items


def _serialize_chunk_cards_for_characters(chunk_summaries: Sequence[Any]) -> str:
    cards: list[dict[str, Any]] = []
    for item in _chunk_dicts(chunk_summaries):
        cards.append(
            {
                "chunk_id": item.get("chunk_id"),
                "chapter_range": item.get("chapter_range"),
                "summary": item.get("summary", ""),
                "story_progress": item.get("story_progress", ""),
                "character_facts": item.get("character_facts", []),
                "active_characters": item.get("active_characters", []),
                "key_events": item.get("key_events", []),
                "public_facts": item.get("public_facts", []),
                "hidden_facts": item.get("hidden_facts", []),
                "private_channel_hooks": item.get("private_channel_hooks", []),
            }
        )
    return json.dumps(cards, ensure_ascii=False, indent=2)


def _serialize_chunk_cards_for_power(chunk_summaries: Sequence[Any]) -> str:
    cards: list[dict[str, Any]] = []
    for item in _chunk_dicts(chunk_summaries):
        cards.append(
            {
                "chunk_id": item.get("chunk_id"),
                "chapter_range": item.get("chapter_range"),
                "summary": item.get("summary", ""),
                "power_facts": item.get("power_facts", []),
                "visible_items": item.get("visible_items", []),
                "abilities_used": item.get("abilities_used", []),
                "character_facts": item.get("character_facts", []),
                "key_events": item.get("key_events", []),
            }
        )
    return json.dumps(cards, ensure_ascii=False, indent=2)


def _story_stage_for_ratio(ratio: float) -> str:
    if ratio < 0.34:
        return "early"
    if ratio < 0.67:
        return "mid"
    return "late"


def _chunk_compact_card(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "chunk_id": item.get("chunk_id"),
        "chapter_range": item.get("chapter_range"),
        "summary": item.get("summary", ""),
        "story_progress": item.get("story_progress", ""),
        "key_events": item.get("key_events", []),
        "active_characters": item.get("active_characters", []),
        "present_locations": item.get("present_locations", []),
        "power_facts": item.get("power_facts", []),
        "faction_facts": item.get("faction_facts", []),
        "public_facts": item.get("public_facts", []),
        "hidden_facts": item.get("hidden_facts", []),
        "tags": item.get("tags", []),
    }


async def _summarize_batch_group(title: str, order: int, chunk_dicts: list[dict[str, Any]]) -> BatchSummary:
    fallback = {
        "summary": "Batch summary unavailable.",
        "story_progress": "Story progression unavailable.",
        "key_events": [],
        "active_characters": [],
        "present_locations": [],
        "power_facts": [],
        "faction_facts": [],
        "public_facts": [],
        "hidden_facts": [],
        "tags": [],
    }
    prompt = (
        "You are building a hierarchical novel knowledge base.\n"
        "Summarize the following chunk cards into one batch summary.\n"
        "Return strict JSON with keys: summary, story_progress, key_events, active_characters, present_locations, power_facts, faction_facts, public_facts, hidden_facts, tags.\n"
        "Keep summary within 220-420 Chinese characters. Keep arrays concise and factual.\n\n"
        f"Novel: {title}\n"
        f"Batch order: {order}\n"
        f"Chunk cards:\n{json.dumps(chunk_dicts, ensure_ascii=False, indent=2)}"
    )
    payload = await legacy._generate_json(
        prompt,
        fallback,
        max_output_tokens=max(900, int(model_config_service.max_output_tokens() * 0.65)),
    )
    total = max(1, len(chunk_dicts))
    ratio = (order - 1) / max(1, total)
    return BatchSummary(
        batch_id=f"batch-{order}",
        order=order,
        title=f"Batch {order}",
        chunk_ids=[str(item.get("chunk_id", "")) for item in chunk_dicts if item.get("chunk_id")],
        chapter_ranges=[str(item.get("chapter_range", "")) for item in chunk_dicts if item.get("chapter_range")],
        story_stage=_story_stage_for_ratio(ratio),
        summary=legacy._safe_str(payload.get("summary"), 1200),
        story_progress=legacy._safe_str(payload.get("story_progress"), 800),
        key_events=legacy._safe_list(payload.get("key_events"), 10),
        active_characters=legacy._safe_list(payload.get("active_characters"), 10),
        present_locations=legacy._safe_list(payload.get("present_locations"), 8),
        power_facts=legacy._safe_list(payload.get("power_facts"), 10),
        faction_facts=legacy._safe_list(payload.get("faction_facts"), 10),
        public_facts=legacy._safe_list(payload.get("public_facts"), 8),
        hidden_facts=legacy._safe_list(payload.get("hidden_facts"), 8),
        tags=legacy._safe_list(payload.get("tags"), 10),
    )


async def _summarize_stage_group(title: str, stage: str, batch_dicts: list[dict[str, Any]]) -> StageSummary:
    fallback = {
        "summary": "Stage summary unavailable.",
        "story_progress": "Stage progression unavailable.",
        "key_conflicts": [],
        "focal_characters": [],
        "focal_locations": [],
        "power_progression": [],
        "faction_movements": [],
        "tags": [],
    }
    prompt = (
        "You are building a hierarchical novel knowledge base.\n"
        "Summarize the following batch summaries into one stage summary.\n"
        "Return strict JSON with keys: summary, story_progress, key_conflicts, focal_characters, focal_locations, power_progression, faction_movements, tags.\n"
        "Keep summary within 260-520 Chinese characters. Focus on stage-level continuity.\n\n"
        f"Novel: {title}\n"
        f"Stage: {stage}\n"
        f"Batch summaries:\n{json.dumps(batch_dicts, ensure_ascii=False, indent=2)}"
    )
    payload = await legacy._generate_json(
        prompt,
        fallback,
        max_output_tokens=max(1000, int(model_config_service.max_output_tokens() * 0.7)),
    )
    return StageSummary(
        stage_id=f"stage-{stage}",
        stage=stage,
        title=f"{stage} stage",
        batch_ids=[str(item.get("batch_id", "")) for item in batch_dicts if item.get("batch_id")],
        chunk_ids=[chunk_id for item in batch_dicts for chunk_id in item.get("chunk_ids", [])][:48],
        summary=legacy._safe_str(payload.get("summary"), 1400),
        story_progress=legacy._safe_str(payload.get("story_progress"), 900),
        key_conflicts=legacy._safe_list(payload.get("key_conflicts"), 10),
        focal_characters=legacy._safe_list(payload.get("focal_characters"), 12),
        focal_locations=legacy._safe_list(payload.get("focal_locations"), 10),
        power_progression=legacy._safe_list(payload.get("power_progression"), 10),
        faction_movements=legacy._safe_list(payload.get("faction_movements"), 10),
        tags=legacy._safe_list(payload.get("tags"), 10),
    )


def _build_hierarchical_layers_sync(
    title: str,
    chunk_summaries: Sequence[Any],
    *,
    batch_size: int = 6,
    progress_callback: ProgressCallback | None = None,
) -> tuple[list[BatchSummary], list[StageSummary]]:
    chunk_dicts = [_chunk_compact_card(item) for item in _chunk_dicts(chunk_summaries)]
    batch_groups = [chunk_dicts[index : index + batch_size] for index in range(0, len(chunk_dicts), batch_size)]
    batch_summaries: list[BatchSummary] = []
    total_batches = len(batch_groups)
    for index, group in enumerate(batch_groups, start=1):
        if progress_callback:
            progress_callback({"stage": "batch-synthesis", "done": index - 1, "total": total_batches, "message": f"building batch {index}/{total_batches}"})
        batch_summaries.append(_run_sync(_summarize_batch_group(title, index, group)))
    if progress_callback and total_batches:
        progress_callback({"stage": "batch-synthesis", "done": total_batches, "total": total_batches, "message": "batch summaries complete"})

    stage_buckets: dict[str, list[BatchSummary]] = {"early": [], "mid": [], "late": []}
    total = max(1, len(batch_summaries))
    for index, batch in enumerate(batch_summaries):
        stage = _story_stage_for_ratio(index / total)
        batch.story_stage = stage
        stage_buckets[stage].append(batch)

    stage_summaries: list[StageSummary] = []
    ordered_stages = ["early", "mid", "late"]
    non_empty = [stage for stage in ordered_stages if stage_buckets[stage]]
    total_stages = len(non_empty)
    for index, stage in enumerate(non_empty, start=1):
        if progress_callback:
            progress_callback({"stage": "stage-synthesis", "done": index - 1, "total": total_stages, "message": f"building {stage} stage"})
        payload = [item.model_dump() for item in stage_buckets[stage]]
        stage_summaries.append(_run_sync(_summarize_stage_group(title, stage, payload)))
    if progress_callback and total_stages:
        progress_callback({"stage": "stage-synthesis", "done": total_stages, "total": total_stages, "message": "stage summaries complete"})
    return batch_summaries, stage_summaries


def _ensure_hierarchical_layers(
    title: str,
    condensed: CondensedArtifact,
    *,
    progress_callback: ProgressCallback | None = None,
) -> CondensedArtifact:
    if condensed.batch_summaries and condensed.stage_summaries:
        return condensed
    batch_summaries, stage_summaries = _build_hierarchical_layers_sync(
        title,
        condensed.chunk_summaries,
        progress_callback=progress_callback,
    )
    condensed.batch_summaries = batch_summaries
    condensed.stage_summaries = stage_summaries
    return condensed


def _serialize_hierarchy_for_global(condensed: CondensedArtifact) -> list[dict[str, Any]]:
    stage_cards = [
        {
            "stage_id": item.stage_id,
            "stage": item.stage,
            "summary": item.summary,
            "story_progress": item.story_progress,
            "key_conflicts": item.key_conflicts,
            "focal_characters": item.focal_characters,
            "focal_locations": item.focal_locations,
            "power_progression": item.power_progression,
            "faction_movements": item.faction_movements,
            "tags": item.tags,
            "chunk_ids": item.chunk_ids,
        }
        for item in condensed.stage_summaries
    ]
    batch_cards = [
        {
            "batch_id": item.batch_id,
            "story_stage": item.story_stage,
            "summary": item.summary,
            "story_progress": item.story_progress,
            "key_events": item.key_events,
            "active_characters": item.active_characters,
            "present_locations": item.present_locations,
            "power_facts": item.power_facts,
            "faction_facts": item.faction_facts,
            "tags": item.tags,
            "chunk_ids": item.chunk_ids,
        }
        for item in condensed.batch_summaries[:18]
    ]
    return [{"stages": stage_cards, "batches": batch_cards}]


async def _synthesize_character_roster(title: str, chunk_summaries: Sequence[Any]) -> dict[str, Any]:
    prompt = f"""
你是小说角色设定整理器。请只依据下面的章节事实卡，提炼这部小说当前最重要、最有可能进入游戏流程的角色。

要求：
1. 只根据事实卡输出，不要编造。
2. 角色名必须是规范名字，不能把“某某是某宗长老”整句当名字。
3. 若同一角色存在别名、马甲或外号，请放入 aliases。
4. level 与 canonical_power 必须尽量写原著正式境界、序列、职业、途径或等级称呼。
5. detailed_background 要能支持游戏内 NPC 档案展示，80-220 字。
6. 最多输出 18 个角色，优先关键人物。
7. 只返回严格 JSON，不要 markdown。

返回 JSON：
{{
  "characters": [
    {{
      "name": "",
      "aliases": ["..."],
      "identity": "",
      "faction": "",
      "level": "",
      "canonical_power": "",
      "detailed_background": "",
      "current_status": "",
      "role": "",
      "personality": "",
      "goals": ["..."],
      "relationships": [{{"target": "", "relation": ""}}],
      "speech_style": "",
      "public_chat_style": "",
      "private_chat_style": "",
      "first_impression": "",
      "public_image": "",
      "hidden_traits": ["..."],
      "signature_items": ["..."],
      "knowledge_scope": ["..."],
      "secret_knowledge": ["..."],
      "default_attitude_to_player_roles": {{}},
      "event_presence": ["..."],
      "event_goals": {{}},
      "trigger_lines": ["..."]
    }}
  ]
}}

小说：{title}
章节事实卡：
{_serialize_chunk_cards_for_characters(chunk_summaries)}
""".strip()
    return await legacy._generate_json(
        prompt,
        CHARACTER_SYNTHESIS_FALLBACK,
        max_output_tokens=max(1400, model_config_service.max_output_tokens()),
    )


async def _synthesize_power_system_clean(title: str, chunk_summaries: Sequence[Any]) -> dict[str, Any]:
    prompt = f"""
你是小说力量体系设定整理器。请只依据下面的章节事实卡，整理这部作品的正式力量体系。

要求：
1. 只输出原著中真实存在或可以从事实卡高置信归纳出的体系信息，不要编造跨类型设定。
2. 必须优先输出正式境界、序列、途径、职业路径、常见武器、资源、晋升条件和风险。
3. 如果是多路径体系（例如不同序列、途径、职业路线），请写入 paths。
4. realm_explanations 必须对每个主要层级给出 30-120 字说明。
5. 不要写“中层战力、高层战力”这种泛化词。
6. 只返回严格 JSON，不要 markdown。

返回 JSON：
{{
  "power_system": {{
    "system_name": "",
    "overview": "",
    "realms": [
      {{
        "rank": 1,
        "name": "",
        "description": "",
        "advancement_requirements": ["..."],
        "common_representatives": ["..."],
        "combat_expectation": "",
        "social_status": "",
        "signature_items": ["..."],
        "path_name": "",
        "profession_tags": ["..."]
      }}
    ],
    "realm_order": ["..."],
    "realm_explanations": {{}},
    "realm_aliases": {{}},
    "paths": [
      {{
        "name": "",
        "alias": ["..."],
        "overview": "",
        "core_professions": ["..."],
        "realm_order": ["..."],
        "realm_explanations": {{}},
        "signature_abilities": ["..."],
        "risk_notes": ["..."],
        "signature_items": ["..."]
      }}
    ],
    "advancement_signals": ["..."],
    "common_weapons": ["..."],
    "special_resources": ["..."],
    "resource_types": ["..."],
    "allowed_common_weapons_by_realm": {{}},
    "risk_notes": ["..."],
    "system_rules": ["..."],
    "cross_world_adapter": []
  }}
}}

小说：{title}
章节事实卡：
{_serialize_chunk_cards_for_power(chunk_summaries)}
""".strip()
    return await legacy._generate_json(
        prompt,
        legacy.POWER_SYNTHESIS_FALLBACK,
        max_output_tokens=max(1600, model_config_service.max_output_tokens()),
    )


def _coerce_relations(raw: Any) -> list[CharacterRelation]:
    items: list[CharacterRelation] = []
    if not isinstance(raw, list):
        return items
    for item in raw[:10]:
        if not isinstance(item, dict):
            continue
        target = legacy._safe_str(item.get("target"), 80)
        relation = legacy._safe_str(item.get("relation"), 80)
        if target and relation:
            items.append(CharacterRelation(target=target, relation=relation))
    return items


def _fallback_character_cards_from_chunks(payload: dict[str, Any]) -> list[CharacterCard]:
    cards: list[CharacterCard] = []
    seen: set[str] = set()
    for chunk in payload.get("_chunk_summaries", []):
        if not isinstance(chunk, dict):
            continue
        lines = legacy._safe_list(chunk.get("character_facts"), 20) + legacy._safe_list(chunk.get("active_characters"), 10)
        for line in lines:
            name, identity = legacy._extract_character_name_and_identity_v2(line, len(cards) + 1)
            normalized = legacy._normalize_character_name_v2(name, name)
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            hint = legacy._infer_level_hint_v2(line)
            cards.append(
                CharacterCard(
                    name=normalized,
                    identity=identity,
                    level=hint,
                    canonical_power=hint,
                    detailed_background=legacy._shorten(line, 220),
                    role="关键角色",
                    first_impression=legacy._shorten(line, 120),
                )
            )
            if len(cards) >= 18:
                return cards
    return cards


def _merge_character_cards(primary: list[CharacterCard], secondary: list[CharacterCard]) -> list[CharacterCard]:
    merged: dict[str, CharacterCard] = {}

    def upsert(card: CharacterCard) -> None:
        name = legacy._normalize_character_name_v2(card.name, card.name)
        if not name:
            return
        original_name = card.name
        card.name = name
        aliases: list[str] = []
        for alias in ([original_name] if original_name and original_name != name else []) + list(card.aliases):
            cleaned = legacy._normalize_character_name_v2(alias, alias).strip()
            if cleaned and cleaned != name and cleaned not in aliases:
                aliases.append(cleaned)
        card.aliases = aliases[:8]
        inferred = legacy._infer_level_hint_v2(" ".join([card.level, card.canonical_power, card.identity, card.detailed_background]))
        if not card.canonical_power and inferred:
            card.canonical_power = inferred
        if not card.level and inferred:
            card.level = inferred
        if not card.detailed_background:
            card.detailed_background = legacy._shorten("；".join([part for part in [card.identity, card.current_status, card.public_image] if part]), 220)

        existing = merged.get(name)
        if existing is None:
            merged[name] = card
            return

        existing.aliases = list(dict.fromkeys(existing.aliases + card.aliases))[:8]
        for field_name in (
            "identity",
            "faction",
            "level",
            "canonical_power",
            "detailed_background",
            "current_status",
            "role",
            "personality",
            "speech_style",
            "public_chat_style",
            "private_chat_style",
            "first_impression",
            "public_image",
        ):
            if not getattr(existing, field_name) and getattr(card, field_name):
                setattr(existing, field_name, getattr(card, field_name))
        existing.goals = list(dict.fromkeys(existing.goals + card.goals))[:10]
        existing.hidden_traits = list(dict.fromkeys(existing.hidden_traits + card.hidden_traits))[:10]
        existing.signature_items = list(dict.fromkeys(existing.signature_items + card.signature_items))[:10]
        existing.knowledge_scope = list(dict.fromkeys(existing.knowledge_scope + card.knowledge_scope))[:12]
        existing.secret_knowledge = list(dict.fromkeys(existing.secret_knowledge + card.secret_knowledge))[:10]
        existing.event_presence = list(dict.fromkeys(existing.event_presence + card.event_presence))[:10]
        existing.trigger_lines = list(dict.fromkeys(existing.trigger_lines + card.trigger_lines))[:10]
        if card.relationships and not existing.relationships:
            existing.relationships = card.relationships[:]
        if card.default_attitude_to_player_roles and not existing.default_attitude_to_player_roles:
            existing.default_attitude_to_player_roles = dict(card.default_attitude_to_player_roles)
        if card.event_goals:
            combined = dict(existing.event_goals)
            for key, value in card.event_goals.items():
                combined[key] = list(dict.fromkeys(combined.get(key, []) + value))[:8]
            existing.event_goals = combined

    for card in primary + secondary:
        upsert(card)
    return list(merged.values())[:24]


def _build_characters_pipeline(payload: dict[str, Any]) -> list[CharacterCard]:
    items = payload.get("characters", [])
    parsed: list[CharacterCard] = []
    if isinstance(items, list):
        for raw in items[:24]:
            if not isinstance(raw, dict):
                continue
            parsed.append(
                CharacterCard(
                    name=legacy._normalize_character_name_v2(legacy._safe_str(raw.get("name"), 80), ""),
                    aliases=legacy._safe_list(raw.get("aliases"), 8),
                    identity=legacy._safe_str(raw.get("identity"), 200),
                    faction=legacy._safe_str(raw.get("faction"), 80),
                    level=legacy._safe_str(raw.get("level"), 80),
                    canonical_power=legacy._safe_str(raw.get("canonical_power"), 80),
                    detailed_background=legacy._safe_str(raw.get("detailed_background"), 320),
                    current_status=legacy._safe_str(raw.get("current_status"), 160),
                    role=legacy._safe_str(raw.get("role"), 80),
                    personality=legacy._safe_str(raw.get("personality"), 160),
                    goals=legacy._safe_list(raw.get("goals"), 8),
                    relationships=_coerce_relations(raw.get("relationships")),
                    speech_style=legacy._safe_str(raw.get("speech_style"), 120),
                    public_chat_style=legacy._safe_str(raw.get("public_chat_style"), 120),
                    private_chat_style=legacy._safe_str(raw.get("private_chat_style"), 120),
                    first_impression=legacy._safe_str(raw.get("first_impression"), 160),
                    public_image=legacy._safe_str(raw.get("public_image"), 160),
                    hidden_traits=legacy._safe_list(raw.get("hidden_traits"), 8),
                    signature_items=legacy._safe_list(raw.get("signature_items"), 8),
                    knowledge_scope=legacy._safe_list(raw.get("knowledge_scope"), 10),
                    secret_knowledge=legacy._safe_list(raw.get("secret_knowledge"), 8),
                    default_attitude_to_player_roles=raw.get("default_attitude_to_player_roles", {}) if isinstance(raw.get("default_attitude_to_player_roles"), dict) else {},
                    event_presence=legacy._safe_list(raw.get("event_presence"), 10),
                    event_goals={str(key): legacy._safe_list(value, 8) for key, value in (raw.get("event_goals", {}) or {}).items()} if isinstance(raw.get("event_goals"), dict) else {},
                    trigger_lines=legacy._safe_list(raw.get("trigger_lines"), 8),
                )
            )
    fallback = _fallback_character_cards_from_chunks(payload)
    if not parsed:
        return fallback
    return _merge_character_cards(parsed, fallback)


def _build_paths(raw: Any) -> list[PowerPathSpec]:
    paths: list[PowerPathSpec] = []
    if not isinstance(raw, list):
        return paths
    for item in raw[:16]:
        if not isinstance(item, dict):
            continue
        path = PowerPathSpec(
            name=legacy._safe_str(item.get("name"), 80),
            alias=legacy._safe_list(item.get("alias"), 8),
            overview=legacy._safe_str(item.get("overview"), 260),
            core_professions=legacy._safe_list(item.get("core_professions"), 8),
            realm_order=legacy._safe_list(item.get("realm_order"), 16),
            realm_explanations={str(key): legacy._safe_str(value, 160) for key, value in (item.get("realm_explanations", {}) or {}).items()} if isinstance(item.get("realm_explanations"), dict) else {},
            signature_abilities=legacy._safe_list(item.get("signature_abilities"), 8),
            risk_notes=legacy._safe_list(item.get("risk_notes"), 8),
            signature_items=legacy._safe_list(item.get("signature_items"), 8),
        )
        if path.name:
            paths.append(path)
    return paths


def _build_power_spec_pipeline(payload: dict[str, Any], characters: list[CharacterCard]) -> PowerSystemSpec:
    raw = payload.get("power_system", {}) if isinstance(payload.get("power_system"), dict) else {}
    realms: list[RealmLevel] = []
    for index, item in enumerate(raw.get("realms", []) if isinstance(raw.get("realms"), list) else []):
        if not isinstance(item, dict):
            continue
        realms.append(
            RealmLevel(
                rank=int(item.get("rank") or index + 1),
                name=legacy._safe_str(item.get("name"), 80),
                description=legacy._safe_str(item.get("description"), 240),
                advancement_requirements=legacy._safe_list(item.get("advancement_requirements"), 8),
                common_representatives=legacy._safe_list(item.get("common_representatives"), 8),
                combat_expectation=legacy._safe_str(item.get("combat_expectation"), 160),
                social_status=legacy._safe_str(item.get("social_status"), 120),
                signature_items=legacy._safe_list(item.get("signature_items"), 8),
                path_name=legacy._safe_str(item.get("path_name"), 80),
                profession_tags=legacy._safe_list(item.get("profession_tags"), 8),
            )
        )

    spec = PowerSystemSpec(
        system_name=legacy._safe_str(raw.get("system_name"), 80),
        overview=legacy._safe_str(raw.get("overview"), 1400),
        realms=realms,
        realm_order=legacy._safe_list(raw.get("realm_order"), 20),
        realm_explanations={str(key): legacy._safe_str(value, 200) for key, value in (raw.get("realm_explanations", {}) or {}).items()} if isinstance(raw.get("realm_explanations"), dict) else {},
        realm_aliases={str(key): legacy._safe_list(value, 8) for key, value in (raw.get("realm_aliases", {}) or {}).items()} if isinstance(raw.get("realm_aliases"), dict) else {},
        paths=_build_paths(raw.get("paths")),
        advancement_signals=legacy._safe_list(raw.get("advancement_signals"), 12),
        common_weapons=legacy._safe_list(raw.get("common_weapons"), 12),
        special_resources=legacy._safe_list(raw.get("special_resources"), 12),
        resource_types=legacy._safe_list(raw.get("resource_types"), 12),
        allowed_common_weapons_by_realm={str(key): legacy._safe_list(value, 10) for key, value in (raw.get("allowed_common_weapons_by_realm", {}) or {}).items()} if isinstance(raw.get("allowed_common_weapons_by_realm"), dict) else {},
        risk_notes=legacy._safe_list(raw.get("risk_notes"), 12),
        system_rules=legacy._safe_list(raw.get("system_rules"), 12),
        cross_world_adapter=legacy._safe_list(raw.get("cross_world_adapter"), 8),
    )

    if not spec.realm_order:
        spec.realm_order = [realm.name for realm in spec.realms if realm.name]
    if not spec.realm_explanations:
        spec.realm_explanations = {realm.name: realm.description for realm in spec.realms if realm.name and realm.description}
    if not spec.system_name:
        joined = "\n".join(
            [
                spec.overview,
                "\n".join(spec.realm_order),
                "\n".join(spec.common_weapons),
                "\n".join(spec.special_resources),
                "\n".join(spec.system_rules),
                "\n".join(card.level or card.canonical_power for card in characters if (card.level or card.canonical_power)),
            ]
        )
        if any(term in joined for term in ["序列", "魔药", "非凡", "途径"]):
            spec.system_name = "序列魔药体系"
        elif any(term in joined for term in ["炼气", "筑基", "金丹", "元婴", "化神"]):
            spec.system_name = "修仙境界体系"
        elif any(term in joined for term in ["后天", "先天", "宗师", "大宗师"]):
            spec.system_name = "武道境界体系"

    if not spec.realm_order:
        inferred: list[str] = []
        for card in characters:
            for value in [card.level, card.canonical_power]:
                hit = legacy._infer_level_hint_v2(value)
                if hit and hit not in inferred:
                    inferred.append(hit)
        for chunk in payload.get("_chunk_summaries", []):
            if not isinstance(chunk, dict):
                continue
            for line in legacy._safe_list(chunk.get("power_facts"), 20):
                for term in legacy._extract_power_keywords_from_text(line).get("realms", []):
                    if term not in inferred:
                        inferred.append(term)
        spec.realm_order = inferred[:20]

    if not spec.realms and spec.realm_order:
        spec.realms = [
            RealmLevel(rank=index + 1, name=name, description=spec.realm_explanations.get(name, ""))
            for index, name in enumerate(spec.realm_order[:16])
        ]

    if not spec.paths:
        path_names: list[str] = []
        for chunk in payload.get("_chunk_summaries", []):
            if not isinstance(chunk, dict):
                continue
            for line in legacy._safe_list(chunk.get("power_facts"), 20) + legacy._safe_list(chunk.get("character_facts"), 20):
                for keyword in ["占卜家", "观众", "水手", "学徒", "偷盗者", "猎人", "律师", "刺客", "阅读者", "囚犯"]:
                    if keyword in line and keyword not in path_names:
                        path_names.append(keyword)
        if path_names and any("序列" in realm for realm in spec.realm_order):
            spec.paths = [
                PowerPathSpec(
                    name=f"{item}途径",
                    core_professions=[item],
                    realm_order=spec.realm_order[:],
                    realm_explanations=dict(spec.realm_explanations),
                )
                for item in path_names[:12]
            ]

    for realm in spec.realms:
        if not realm.description and realm.name in spec.realm_explanations:
            realm.description = spec.realm_explanations[realm.name]
        if not realm.signature_items and realm.name in spec.allowed_common_weapons_by_realm:
            realm.signature_items = spec.allowed_common_weapons_by_realm[realm.name][:8]

    return spec


def _make_entity_id(kind: str, name: str) -> str:
    slug = re.sub(r"[^a-z0-9_\u4e00-\u9fff]+", "_", (name or "").strip().lower()).strip("_")
    return f"{kind}:{slug or 'unknown'}"


def _build_world_graph(
    *,
    characters: list[CharacterCard],
    factions: list[FactionCard],
    locations: list[LocationCard],
    event_templates: list[Any],
    timeline: list[TimelineEvent],
    power_system: PowerSystemSpec,
) -> WorldGraph:
    nodes: list[EntityNode] = []
    edges: list[KnowledgeGraphEdge] = []
    alias_to_entity: dict[str, str] = {}
    faction_ids: dict[str, str] = {}
    location_ids: dict[str, str] = {}
    event_ids: dict[str, str] = {}

    def register_alias(name: str, entity_id: str) -> None:
        normalized = legacy._normalize_character_name_v2(name, name).strip().lower()
        if normalized:
            alias_to_entity[normalized] = entity_id

    for faction in factions:
        if not faction.name:
            continue
        entity_id = _make_entity_id("faction", faction.name)
        faction_ids[faction.name] = entity_id
        nodes.append(
            EntityNode(
                entity_id=entity_id,
                entity_type="faction",
                name=faction.name,
                canonical_name=faction.name,
                description=faction.description,
                attributes={"alignment": faction.alignment},
            )
        )

    for location in locations:
        if not location.name:
            continue
        entity_id = _make_entity_id("location", location.name)
        location_ids[location.name] = entity_id
        nodes.append(
            EntityNode(
                entity_id=entity_id,
                entity_type="location",
                name=location.name,
                canonical_name=location.name,
                description=location.description,
                attributes={
                    "type": location.location_type,
                    "danger_level": location.danger_level,
                },
            )
        )
        if location.controlling_faction and location.controlling_faction in faction_ids:
            edges.append(
                KnowledgeGraphEdge(
                    source_id=faction_ids[location.controlling_faction],
                    relation="CONTROLS",
                    target_id=entity_id,
                )
            )

    for event in event_templates:
        if not getattr(event, "name", ""):
            continue
        entity_id = _make_entity_id("event", event.event_id or event.name)
        event_ids[event.event_id] = entity_id
        event_ids[event.name] = entity_id
        nodes.append(
            EntityNode(
                entity_id=entity_id,
                entity_type="event",
                name=event.name,
                canonical_name=event.name,
                description=getattr(event, "summary", ""),
                attributes={
                    "stage": getattr(event, "stage", ""),
                    "chapter_range": getattr(event, "chapter_range", ""),
                },
            )
        )
        for location_name in getattr(event, "related_locations", []) or []:
            if location_name in location_ids:
                edges.append(
                    KnowledgeGraphEdge(
                        source_id=entity_id,
                        relation="HAPPENS_AT",
                        target_id=location_ids[location_name],
                        evidence_chunk_ids=list(getattr(event, "source_chunk_ids", []) or []),
                    )
                )

    for card in characters:
        if not card.name:
            continue
        entity_id = _make_entity_id("character", card.name)
        nodes.append(
            EntityNode(
                entity_id=entity_id,
                entity_type="character",
                name=card.name,
                canonical_name=card.name,
                aliases=list(card.aliases),
                description=card.detailed_background or card.identity or card.first_impression,
                attributes={
                    "identity": card.identity,
                    "faction": card.faction,
                    "level": card.level,
                    "canonical_power": card.canonical_power,
                    "role": card.role,
                },
            )
        )
        register_alias(card.name, entity_id)
        for alias in card.aliases:
            register_alias(alias, entity_id)
        if card.faction and card.faction in faction_ids:
            edges.append(KnowledgeGraphEdge(source_id=entity_id, relation="BELONGS_TO", target_id=faction_ids[card.faction]))
        for event_name in card.event_presence:
            event_id = event_ids.get(event_name) or event_ids.get(next((item.event_id for item in event_templates if item.name == event_name), ""))
            if event_id:
                edges.append(KnowledgeGraphEdge(source_id=entity_id, relation="APPEARS_IN", target_id=event_id))
        for relation in card.relationships:
            target_name = legacy._normalize_character_name_v2(relation.target, relation.target)
            if target_name:
                target_id = _make_entity_id("character", target_name)
                edges.append(KnowledgeGraphEdge(source_id=entity_id, relation=relation.relation or "RELATES_TO", target_id=target_id))
        for item in card.signature_items[:8]:
            item_id = _make_entity_id("item", item)
            nodes.append(
                EntityNode(
                    entity_id=item_id,
                    entity_type="item",
                    name=item,
                    canonical_name=item,
                )
            )
            edges.append(KnowledgeGraphEdge(source_id=entity_id, relation="USES", target_id=item_id))
        if card.canonical_power or card.level:
            power_name = card.canonical_power or card.level
            power_id = _make_entity_id("power_realm", power_name)
            nodes.append(
                EntityNode(
                    entity_id=power_id,
                    entity_type="power_realm",
                    name=power_name,
                    canonical_name=power_name,
                    description=power_system.realm_explanations.get(power_name, ""),
                )
            )
            edges.append(KnowledgeGraphEdge(source_id=entity_id, relation="AT_REALM", target_id=power_id))

    for realm in power_system.realms:
        if not realm.name:
            continue
        realm_id = _make_entity_id("power_realm", realm.name)
        nodes.append(
            EntityNode(
                entity_id=realm_id,
                entity_type="power_realm",
                name=realm.name,
                canonical_name=realm.name,
                description=realm.description,
                attributes={
                    "rank": str(realm.rank),
                    "path_name": realm.path_name,
                    "combat_expectation": realm.combat_expectation,
                },
            )
        )
    for path in power_system.paths:
        if not path.name:
            continue
        path_id = _make_entity_id("power_path", path.name)
        nodes.append(
            EntityNode(
                entity_id=path_id,
                entity_type="power_path",
                name=path.name,
                canonical_name=path.name,
                aliases=list(path.alias),
                description=path.overview,
            )
        )
        for realm_name in path.realm_order:
            if realm_name:
                edges.append(
                    KnowledgeGraphEdge(
                        source_id=path_id,
                        relation="HAS_REALM",
                        target_id=_make_entity_id("power_realm", realm_name),
                    )
                )
        for alias in path.alias:
            register_alias(alias, path_id)

    for item in timeline:
        if not item.label:
            continue
        node_id = _make_entity_id("timeline", item.label)
        nodes.append(
            EntityNode(
                entity_id=node_id,
                entity_type="timeline",
                name=item.label,
                canonical_name=item.label,
                description=item.summary,
                attributes={"stage": item.stage, "importance": item.importance},
            )
        )
        for event_name in item.related_characters:
            character_name = legacy._normalize_character_name_v2(event_name, event_name)
            if character_name:
                edges.append(
                    KnowledgeGraphEdge(
                        source_id=_make_entity_id("character", character_name),
                        relation="ACTIVE_DURING",
                        target_id=node_id,
                    )
                )

    dedup_nodes: dict[str, EntityNode] = {}
    for node in nodes:
        if node.entity_id not in dedup_nodes:
            dedup_nodes[node.entity_id] = node
    dedup_edges: dict[tuple[str, str, str], KnowledgeGraphEdge] = {}
    for edge in edges:
        key = (edge.source_id, edge.relation, edge.target_id)
        if key not in dedup_edges:
            dedup_edges[key] = edge
        else:
            existing = dedup_edges[key]
            existing.weight = max(existing.weight, edge.weight)
            existing.evidence_chunk_ids = list(dict.fromkeys(existing.evidence_chunk_ids + edge.evidence_chunk_ids))

    return WorldGraph(
        nodes=list(dedup_nodes.values()),
        edges=list(dedup_edges.values()),
        alias_to_entity=alias_to_entity,
    )


def _build_event_windows(
    condensed: CondensedArtifact,
    event_templates: list[Any],
    game_nodes: list[GameNode],
) -> list[EventWindow]:
    chunk_map = {item.chunk_id: item for item in condensed.chunk_summaries}
    order_map = {item.chunk_id: int(getattr(item, "order", 0) or 0) for item in condensed.chunk_summaries}
    reverse_map = {order: chunk_id for chunk_id, order in order_map.items()}
    nodes_by_event: dict[str, list[GameNode]] = {}
    for node in game_nodes:
        nodes_by_event.setdefault(node.event_id, []).append(node)

    def expand_window(source_ids: list[str], radius: int = 2) -> list[str]:
        expanded: list[str] = []
        for chunk_id in source_ids:
            if not chunk_id:
                continue
            expanded.append(chunk_id)
            center = order_map.get(chunk_id)
            if center is None:
                continue
            for offset in range(1, radius + 1):
                for near in (center - offset, center + offset):
                    near_id = reverse_map.get(near)
                    if near_id:
                        expanded.append(near_id)
        expanded = [item for item in dict.fromkeys(expanded) if item in chunk_map]
        if not expanded:
            return []
        start_order = order_map.get(expanded[0], 0)
        end_order = order_map.get(expanded[-1], start_order)
        contiguous = [reverse_map[item] for item in range(start_order, end_order + 1) if item in reverse_map]
        return [item for item in contiguous if item in chunk_map]

    windows: list[EventWindow] = []
    for event in event_templates:
        related_nodes = nodes_by_event.get(event.event_id, [])
        source_ids = list(event.source_chunk_ids or [])
        for node in related_nodes:
            source_ids.extend(list(node.source_chunk_ids or []))
        if not source_ids:
            for chunk in condensed.chunk_summaries:
                haystack = " ".join(
                    [
                        chunk.summary,
                        chunk.story_progress,
                        " ".join(chunk.key_events),
                        " ".join(chunk.active_characters),
                        " ".join(chunk.present_locations),
                    ]
                )
                if event.name and event.name in haystack:
                    source_ids.append(chunk.chunk_id)
        source_ids = [item for item in dict.fromkeys(source_ids) if item in chunk_map]
        if not source_ids:
            continue
        window_chunk_ids = expand_window(source_ids)
        if not window_chunk_ids:
            continue
        chunk_cards = [chunk_map[item] for item in window_chunk_ids if item in chunk_map]
        first_order = order_map.get(window_chunk_ids[0], 0)
        last_order = order_map.get(window_chunk_ids[-1], first_order)
        prelude_chunk = chunk_map.get(reverse_map.get(first_order - 1, ""), None)
        consequence_chunk = chunk_map.get(reverse_map.get(last_order + 1, ""), None)
        involved_characters = _dedupe(list(event.involved_characters) + [name for chunk in chunk_cards for name in chunk.active_characters])
        related_locations = _dedupe(list(event.related_locations) + [name for chunk in chunk_cards for name in chunk.present_locations])
        active_npcs = _dedupe([name for node in related_nodes for name in node.active_npcs] + list(event.spawn_npcs) + involved_characters)
        key_conflicts = _dedupe(list(event.stakes) + [name for chunk in chunk_cards for name in chunk.key_events[:2]])
        summary_parts = [event.summary] + [chunk.summary for chunk in chunk_cards[:3] if chunk.summary]
        windows.append(
            EventWindow(
                window_id=f"window::{event.event_id}",
                event_id=event.event_id,
                title=event.name,
                story_stage=event.stage or (related_nodes[0].story_stage if related_nodes else "mid"),
                chapter_range=event.chapter_range or " / ".join(_dedupe([chunk.chapter_range for chunk in chunk_cards if chunk.chapter_range])[:2]),
                start_chunk_id=window_chunk_ids[0],
                end_chunk_id=window_chunk_ids[-1],
                chunk_ids=window_chunk_ids,
                source_chunk_ids=source_ids,
                node_ids=[node.node_id for node in related_nodes],
                summary=legacy._safe_str(" ".join(part for part in summary_parts if part), 1000),
                prelude_summary=legacy._safe_str((prelude_chunk.summary if prelude_chunk else ""), 360),
                consequence_summary=legacy._safe_str((consequence_chunk.summary if consequence_chunk else ""), 360),
                player_objective=event.immediate_goal or (related_nodes[0].player_objective if related_nodes else ""),
                survival_goal=event.survival_goal or (related_nodes[0].survival_goal if related_nodes else ""),
                objective_type=event.objective_type or (related_nodes[0].objective_type if related_nodes else ""),
                objective_target=event.objective_target or (related_nodes[0].objective_target if related_nodes else ""),
                time_pressure=event.time_pressure or (related_nodes[0].mission_deadline if related_nodes else ""),
                active_npcs=active_npcs[:8],
                involved_characters=involved_characters[:10],
                related_locations=related_locations[:6],
                key_conflicts=key_conflicts[:6],
                failure_conditions=list(event.failure_conditions[:4]),
                success_conditions=list(event.success_conditions[:4]),
                public_channel_context=list((related_nodes[0].public_channel_context if related_nodes else [])[:4]) or list(event.public_channel_seed[:4]),
                selection_weight=max(1, int(getattr(event, "importance_score", 0) or 0) + len(window_chunk_ids) * 2 + len(active_npcs)),
                importance_score=int(getattr(event, "importance_score", 50) or 50),
            )
        )
    return windows


def _build_event_history_graph(
    event_templates: list[Any],
    event_windows: Sequence[EventWindow],
    timeline: Sequence[TimelineEvent],
) -> EventHistoryGraph:
    if not event_templates:
        return EventHistoryGraph()
    windows_by_event: dict[str, list[EventWindow]] = {}
    for window in event_windows:
        windows_by_event.setdefault(window.event_id, []).append(window)
    timeline_rank: dict[str, int] = {}
    for index, item in enumerate(timeline):
        label = str(getattr(item, "label", "") or "").strip()
        if label:
            timeline_rank[label] = index

    def chapter_key(chapter_range: str) -> int:
        text = str(chapter_range or "").strip()
        match = re.search(r"(\d+)", text)
        return int(match.group(1)) if match else 10**9

    ordered_events = sorted(
        event_templates,
        key=lambda event: (
            min((chapter_key(window.chapter_range) for window in windows_by_event.get(event.event_id, []) if window.chapter_range), default=chapter_key(getattr(event, "chapter_range", ""))),
            timeline_rank.get(getattr(event, "name", ""), 10**8),
            -int(getattr(event, "importance_score", 0) or 0),
        ),
    )
    nodes: list[EventHistoryNode] = []
    edges: list[EventHistoryEdge] = []
    event_ids = [event.event_id for event in ordered_events if getattr(event, "event_id", "")]
    for index, event in enumerate(ordered_events):
        related_windows = sorted(
            windows_by_event.get(event.event_id, []),
            key=lambda item: (-(int(item.importance_score or 0)), -(int(item.selection_weight or 0))),
        )
        primary = related_windows[0] if related_windows else None
        previous_event_ids = [event_ids[index - 1]] if index > 0 else []
        next_event_ids = [event_ids[index + 1]] if index + 1 < len(event_ids) else []
        good_event_ids = [event_ids[index + 1]] if index + 1 < len(event_ids) else []
        neutral_event_ids = [event_ids[min(index + 1, len(event_ids) - 1)]] if index + 1 < len(event_ids) else []
        bad_event_ids = [event_ids[index + 2]] if index + 2 < len(event_ids) else (next_event_ids[:] if next_event_ids else [])
        node = EventHistoryNode(
            history_id=f"history-{event.event_id}",
            event_id=event.event_id,
            title=getattr(primary, "title", "") or event.name,
            stage=event.stage,
            chapter_range=getattr(primary, "chapter_range", "") or event.chapter_range,
            summary=getattr(primary, "summary", "") or event.summary,
            prelude_summary=getattr(primary, "prelude_summary", "") or event.trigger_context,
            consequence_summary=getattr(primary, "consequence_summary", "") or event.canonical_outcome,
            objective_type=getattr(primary, "objective_type", "") or event.objective_type,
            objective_target=getattr(primary, "objective_target", "") or event.objective_target,
            time_pressure=getattr(primary, "time_pressure", "") or event.time_pressure,
            key_characters=_dedupe(list(getattr(primary, "involved_characters", []) or []) + list(event.involved_characters))[:8],
            key_locations=_dedupe(list(getattr(primary, "related_locations", []) or []) + list(event.related_locations))[:4],
            source_chunk_ids=list(getattr(primary, "chunk_ids", []) or []) or list(event.source_chunk_ids),
            window_ids=[window.window_id for window in related_windows],
            importance_score=max(int(getattr(primary, "importance_score", 0) or 0), int(getattr(event, "importance_score", 0) or 0)),
            entry_weight=max(int(getattr(primary, "selection_weight", 1) or 1), 1),
            previous_event_ids=previous_event_ids,
            next_event_ids=next_event_ids,
            good_event_ids=good_event_ids,
            neutral_event_ids=neutral_event_ids,
            bad_event_ids=bad_event_ids,
            terminal=index == len(ordered_events) - 1,
        )
        nodes.append(node)
        for target_id in next_event_ids:
            edges.append(EventHistoryEdge(source_event_id=event.event_id, relation="PRECEDES", target_event_id=target_id, weight=2))
        for target_id in good_event_ids:
            edges.append(EventHistoryEdge(source_event_id=event.event_id, relation="GOOD_BRANCH", target_event_id=target_id, weight=3))
        for target_id in neutral_event_ids:
            edges.append(EventHistoryEdge(source_event_id=event.event_id, relation="NEUTRAL_BRANCH", target_event_id=target_id, weight=2))
        for target_id in bad_event_ids:
            edges.append(EventHistoryEdge(source_event_id=event.event_id, relation="BAD_BRANCH", target_event_id=target_id, weight=1))
    entry_event_ids = [nodes[0].event_id] if nodes else []
    terminal_event_ids = [node.event_id for node in nodes if node.terminal]
    return EventHistoryGraph(nodes=nodes, edges=edges, entry_event_ids=entry_event_ids, terminal_event_ids=terminal_event_ids)


def _build_layered_rag_index(
    *,
    rag_chunks: list[RagChunk],
    characters: list[CharacterCard],
    factions: list[FactionCard],
    locations: list[LocationCard],
    event_templates: list[Any],
    game_nodes: list[GameNode],
    power_system: PowerSystemSpec,
    batch_summaries: Sequence[BatchSummary],
    stage_summaries: Sequence[StageSummary],
    event_windows: Sequence[EventWindow],
) -> LayeredRagIndex:
    layers: dict[str, list[str]] = {
        "original": [],
        "world": [],
        "character": [],
        "event": [],
        "power": [],
        "timeline": [],
        "dialogue": [],
    }
    entity_chunks: dict[str, list[str]] = {}
    event_chunks: dict[str, list[str]] = {}
    location_chunks: dict[str, list[str]] = {}
    faction_chunks: dict[str, list[str]] = {}
    chapter_chunks: dict[str, list[str]] = {}
    power_term_chunks: dict[str, list[str]] = {}
    chunk_layers: dict[str, list[str]] = {}
    batch_chunks: dict[str, list[str]] = {}
    stage_chunks: dict[str, list[str]] = {}
    batch_to_chunks: dict[str, list[str]] = {}
    stage_to_batches: dict[str, list[str]] = {}
    node_to_chunks: dict[str, list[str]] = {}
    event_to_nodes: dict[str, list[str]] = {}
    event_window_chunks: dict[str, list[str]] = {}
    event_to_windows: dict[str, list[str]] = {}

    def add(mapping: dict[str, list[str]], key: str, chunk_id: str) -> None:
        if not key:
            return
        mapping.setdefault(key, [])
        if chunk_id not in mapping[key]:
            mapping[key].append(chunk_id)

    raw_chunk_ids = {chunk.chunk_id for chunk in rag_chunks if not chunk.chunk_id.startswith(("batch::", "stage::"))}

    for batch in batch_summaries:
        batch_to_chunks[batch.batch_id] = [chunk_id for chunk_id in batch.chunk_ids if chunk_id]
        batch_chunk_id = f"batch::{batch.batch_id}"
        if batch_chunk_id in {chunk.chunk_id for chunk in rag_chunks}:
            add(batch_chunks, batch.batch_id, batch_chunk_id)

    for stage in stage_summaries:
        stage_to_batches[stage.stage] = [batch_id for batch_id in stage.batch_ids if batch_id]
        stage_chunk_id = f"stage::{stage.stage_id}"
        if stage_chunk_id in {chunk.chunk_id for chunk in rag_chunks}:
            add(stage_chunks, stage.stage, stage_chunk_id)

    for chunk in rag_chunks:
        chunk_id = chunk.chunk_id
        hierarchy: list[str] = []
        if chunk_id.startswith("stage::"):
            base_layer = "world"
            hierarchy.append("stage")
        elif chunk_id.startswith("batch::"):
            base_layer = "event"
            hierarchy.append("batch")
        else:
            base_layer = "original" if chunk.raw_excerpt else "world"
            hierarchy.append("chunk")
        if chunk.source_type in {"dialogue", "conversation"}:
            base_layer = "dialogue"
        elif chunk.event_refs:
            base_layer = "event"
        elif chunk.character_refs:
            base_layer = "character"
        elif chunk.location_refs or chunk.faction_refs:
            base_layer = "world"
        elif any(term in (chunk.text or "") for term in power_system.realm_order + [path.name for path in power_system.paths]):
            base_layer = "power"
        if chunk_id not in layers[base_layer]:
            layers[base_layer].append(chunk_id)
        chunk_layers[chunk_id] = list(dict.fromkeys(chunk_layers.get(chunk_id, []) + hierarchy))

        for ref in chunk.character_refs:
            add(entity_chunks, legacy._normalize_character_name_v2(ref, ref), chunk_id)
        for ref in chunk.event_refs:
            add(event_chunks, ref, chunk_id)
        for ref in chunk.location_refs:
            add(location_chunks, ref, chunk_id)
        for ref in chunk.faction_refs:
            add(faction_chunks, ref, chunk_id)
        for chapter_id in chunk.chapter_ids:
            add(chapter_chunks, chapter_id, chunk_id)
        for term in power_system.realm_order + power_system.common_weapons + power_system.special_resources + [path.name for path in power_system.paths]:
            if term and term in (chunk.text or "") + "\n" + (chunk.raw_excerpt or ""):
                add(power_term_chunks, term, chunk_id)

    for batch in batch_summaries:
        stage_label = batch.story_stage or "mid"
        batch_chunk_id = f"batch::{batch.batch_id}"
        if batch_chunk_id in chunk_layers:
            chunk_layers[batch_chunk_id] = list(dict.fromkeys(chunk_layers.get(batch_chunk_id, []) + ["batch", stage_label]))
        for chunk_id in batch.chunk_ids:
            if chunk_id in raw_chunk_ids:
                chunk_layers[chunk_id] = list(dict.fromkeys(chunk_layers.get(chunk_id, []) + ["chunk", stage_label]))

    for stage in stage_summaries:
        stage_chunk_id = f"stage::{stage.stage_id}"
        if stage_chunk_id in chunk_layers:
            chunk_layers[stage_chunk_id] = list(dict.fromkeys(chunk_layers.get(stage_chunk_id, []) + ["stage", stage.stage]))

    for event in event_templates:
        event_chunks.setdefault(event.event_id, [])
        for chunk_id in event.source_chunk_ids:
            add(event_chunks, event.event_id, chunk_id)
            add(event_chunks, event.name, chunk_id)

    for node in game_nodes:
        event_to_nodes.setdefault(node.event_id, [])
        if node.node_id not in event_to_nodes[node.event_id]:
            event_to_nodes[node.event_id].append(node.node_id)
        node_to_chunks.setdefault(node.node_id, [])
        for chunk_id in node.source_chunk_ids:
            add(node_to_chunks, node.node_id, chunk_id)
            add(event_chunks, node.event_id, chunk_id)

    for window in event_windows:
        event_window_chunks[window.window_id] = list(window.chunk_ids)
        event_to_windows.setdefault(window.event_id, [])
        if window.window_id not in event_to_windows[window.event_id]:
            event_to_windows[window.event_id].append(window.window_id)
        for chunk_id in window.chunk_ids:
            add(event_chunks, window.event_id, chunk_id)

    for card in characters:
        canonical = legacy._normalize_character_name_v2(card.name, card.name)
        if canonical not in entity_chunks:
            entity_chunks[canonical] = []
        for alias in [card.name, *card.aliases]:
            normalized = legacy._normalize_character_name_v2(alias, alias)
            if normalized and canonical in entity_chunks:
                entity_chunks[normalized] = list(dict.fromkeys(entity_chunks.get(normalized, []) + entity_chunks[canonical]))

    return LayeredRagIndex(
        layers=layers,
        chunk_layers=chunk_layers,
        entity_chunks=entity_chunks,
        event_chunks=event_chunks,
        location_chunks=location_chunks,
        faction_chunks=faction_chunks,
        chapter_chunks=chapter_chunks,
        power_term_chunks=power_term_chunks,
        batch_chunks=batch_chunks,
        stage_chunks=stage_chunks,
        batch_to_chunks=batch_to_chunks,
        stage_to_batches=stage_to_batches,
        node_to_chunks=node_to_chunks,
        event_to_nodes=event_to_nodes,
        event_window_chunks=event_window_chunks,
        event_to_windows=event_to_windows,
    )


def _match_objective_type(text: str) -> str:
    source = (text or "").lower()
    if not source:
        return "investigate_truth"
    if any(token in source for token in ["survive", "survival", "存活", "活过", "撑过", "逃亡"]):
        return "survive_deadline"
    if any(token in source for token in ["ritual", "仪式", "献祭", "召唤"]):
        return "stop_ritual"
    if any(token in source for token in ["treasure", "宝物", "法宝", "封印物", "遗物", "秘宝", "夺宝"]):
        return "seize_treasure"
    if any(token in source for token in ["kill", "刺杀", "诛杀", "追杀", "清除"]):
        return "kill_target"
    if any(token in source for token in ["protect", "护送", "守住", "救下", "保住"]):
        return "protect_target"
    if any(token in source for token in ["occupy", "夺取地点", "守城", "据守", "攻占"]):
        return "seize_location"
    if any(token in source for token in ["escape", "潜逃", "撤离", "脱身"]):
        return "escape_pursuit"
    if any(token in source for token in ["alliance", "结盟", "谈判", "说服"]):
        return "negotiate_alliance"
    return "investigate_truth"


def _objective_target_for(event: Any, chunk_map: dict[str, dict[str, Any]]) -> str:
    if getattr(event, "objective_target", ""):
        return str(event.objective_target)
    if getattr(event, "related_locations", None):
        return str(event.related_locations[0])
    if getattr(event, "involved_characters", None):
        return str(event.involved_characters[0])
    for chunk_id in getattr(event, "source_chunk_ids", []) or []:
        chunk = chunk_map.get(chunk_id, {})
        key_events = chunk.get("key_events", [])
        if key_events:
            return str(key_events[0])
    return getattr(event, "name", "")


def _time_pressure_for(event: Any, chunk_map: dict[str, dict[str, Any]]) -> str:
    if getattr(event, "time_pressure", ""):
        return str(event.time_pressure)
    combined = " ".join(
        filter(
            None,
            [
                getattr(event, "summary", ""),
                getattr(event, "trigger_context", ""),
                " ".join(str(chunk_map.get(chunk_id, {}).get("story_progress", "")) for chunk_id in getattr(event, "source_chunk_ids", []) or []),
            ],
        )
    )
    if any(token in combined for token in ["三日", "三天", "3天"]):
        return "三天内"
    if any(token in combined for token in ["今夜", "今晚", "子夜", "天亮前"]):
        return "今夜结束前"
    if any(token in combined for token in ["仪式开始前", "祭典前"]):
        return "仪式开始前"
    if any(token in combined for token in ["拍卖结束前", "开战前", "大战前"]):
        return "关键冲突爆发前"
    return ""


def _main_goal_for(event: Any, objective_type: str, target: str, time_pressure: str) -> str:
    deadline = time_pressure or "当前事件窗口内"
    if getattr(event, "immediate_goal", ""):
        return str(event.immediate_goal)
    if objective_type == "kill_target":
        return f"在{deadline}击杀或阻止{target}。"
    if objective_type == "seize_treasure":
        return f"在{deadline}夺得{target}并带离现场。"
    if objective_type == "protect_target":
        return f"在{deadline}保住{target}，避免其被敌对势力控制或击杀。"
    if objective_type == "survive_deadline":
        return f"在{target or '事件区域'}中撑到{deadline}，并保留行动能力。"
    if objective_type == "stop_ritual":
        return f"在{deadline}阻止与{target}相关的仪式或关键步骤。"
    if objective_type == "seize_location":
        return f"在{deadline}掌控{target}并稳住局面。"
    if objective_type == "escape_pursuit":
        return f"在{deadline}从{target or '追杀网'}中脱身。"
    if objective_type == "negotiate_alliance":
        return f"在{deadline}说服或争取{target}站到你这边。"
    return f"在{deadline}查明与{target or getattr(event, 'name', '当前事件')}相关的真相，并完成关键切入。"


def _success_conditions_for(event: Any, objective_type: str, target: str) -> list[str]:
    existing = [item for item in getattr(event, "success_conditions", []) if item]
    if existing:
        return existing[:4]
    if objective_type == "kill_target":
        return [f"{target}失去继续主导事件的能力", "你没有在公开场合暴露真实底牌"]
    if objective_type == "seize_treasure":
        return [f"成功取得{target}", "脱离现场时仍保有该目标"]
    if objective_type == "protect_target":
        return [f"{target}存活并保持可控", "敌对势力未提前完成既定目标"]
    if objective_type == "survive_deadline":
        return ["在限定时间内保持存活", "没有被卷入必死级正面冲突"]
    if objective_type == "stop_ritual":
        return ["仪式关键步骤被中断", "幕后主导者无法按原计划推进"]
    if objective_type == "seize_location":
        return [f"成功控制{target}", "局势没有在你接管后立即失控"]
    if objective_type == "escape_pursuit":
        return ["摆脱主要追踪者", "保住关键情报或关键物品"]
    if objective_type == "negotiate_alliance":
        return [f"{target}公开或私下提供协助", "未在谈判中暴露不该暴露的信息"]
    return [f"摸清{target or getattr(event, 'name', '当前事件')}的真实局势", "完成事件的第一轮有效切入"]


def _secondary_objectives_for(event: Any, objective_type: str, target: str) -> list[str]:
    seed = list(getattr(event, "secondary_objectives", []) or [])
    seed.extend(getattr(event, "suggested_opening_actions", []) or [])
    seed.extend((getattr(event, "stakes", []) or [])[:2])
    if objective_type in {"kill_target", "protect_target"}:
        seed.append("提前确认现场各方立场与隐藏战力。")
    if objective_type == "seize_treasure":
        seed.append("提前摸清宝物现身条件与撤离路线。")
    if objective_type == "stop_ritual":
        seed.append("查清仪式材料、主持者与触发节点。")
    if objective_type == "survive_deadline":
        seed.append("准备可持续使用的物资、退路与藏身点。")
    if objective_type == "investigate_truth":
        seed.append(f"从与{target or getattr(event, 'name', '事件')}最相关的人与地点开始收集线索。")
    return legacy._dedupe(seed)[:5]


def _reward_hints_for(event: Any, objective_type: str, target: str) -> list[str]:
    rewards = list(getattr(event, "reward_hints", []) or [])
    if rewards:
        return legacy._dedupe(rewards)[:4]
    if objective_type == "seize_treasure":
        rewards.extend([f"与{target}相关的资源或核心秘藏", "事件后续的话语权"])
    elif objective_type == "kill_target":
        rewards.extend(["敌对势力断层期的空档", "关键战利品或遗留线索"])
    elif objective_type == "protect_target":
        rewards.extend(["关键人物的信任", "后续剧情中的稳定盟友"])
    else:
        rewards.extend(["新的情报入口", "后续节点的主动选择权"])
    return legacy._dedupe(rewards)[:4]


def _goal_event_type(event: Any, objective_type: str) -> str:
    if getattr(event, "event_type", ""):
        return str(event.event_type)
    mapping = {
        "kill_target": "assassination",
        "seize_treasure": "treasure_competition",
        "protect_target": "escort_or_protection",
        "survive_deadline": "survival_trial",
        "stop_ritual": "ritual_interruption",
        "seize_location": "location_conflict",
        "escape_pursuit": "escape_and_pursuit",
        "negotiate_alliance": "alliance_negotiation",
        "investigate_truth": "mystery_investigation",
    }
    return mapping.get(objective_type, "mystery_investigation")


def _enrich_event_templates_goal_model(
    event_templates: list[Any],
    chunk_summaries: Sequence[Any],
) -> list[Any]:
    chunk_map = {
        getattr(item, "chunk_id", ""): (item.model_dump() if hasattr(item, "model_dump") else item)
        for item in chunk_summaries
    }
    enriched: list[Any] = []
    for event in event_templates:
        objective_type = _match_objective_type(
            " ".join(
                filter(
                    None,
                    [
                        getattr(event, "event_type", ""),
                        getattr(event, "summary", ""),
                        getattr(event, "immediate_goal", ""),
                        " ".join(getattr(event, "stakes", []) or []),
                    ],
                )
            )
        )
        target = _objective_target_for(event, chunk_map)
        time_pressure = _time_pressure_for(event, chunk_map)
        enriched.append(
            event.model_copy(
                update={
                    "event_type": _goal_event_type(event, objective_type),
                    "objective_type": objective_type,
                    "objective_target": target,
                    "time_pressure": time_pressure,
                    "immediate_goal": _main_goal_for(event, objective_type, target, time_pressure),
                    "success_conditions": _success_conditions_for(event, objective_type, target),
                    "failure_conditions": legacy._dedupe(
                        list(getattr(event, "failure_conditions", []) or [])
                        + (["在错误时间公开暴露真实来历或底牌。"] if objective_type != "escape_pursuit" else [])
                    )[:4],
                    "secondary_objectives": _secondary_objectives_for(event, objective_type, target),
                    "reward_hints": _reward_hints_for(event, objective_type, target),
                    "narrative_hook": getattr(event, "narrative_hook", "")
                    or f"{getattr(event, 'name', '当前事件')}正在逼近失控边缘，你必须在局势封死前切入。",
                    "suggested_opening_actions": legacy._dedupe(
                        list(getattr(event, "suggested_opening_actions", []) or [])
                        + _secondary_objectives_for(event, objective_type, target)
                    )[:4],
                    "spawn_npcs": legacy._dedupe(
                        list(getattr(event, "spawn_npcs", []) or [])
                        + list(getattr(event, "involved_characters", [])[:3])
                    )[:6],
                }
            )
        )
    return enriched


def _enrich_game_nodes_goal_model(
    game_nodes: list[GameNode],
    event_templates: list[Any],
) -> list[GameNode]:
    event_map = {item.event_id: item for item in event_templates}
    enriched: list[GameNode] = []
    for node in game_nodes:
        event = event_map.get(node.event_id)
        if event is None:
            enriched.append(node)
            continue
        mandatory = list(node.mandatory_actions or [])
        if not mandatory and event.suggested_opening_actions:
            mandatory = event.suggested_opening_actions[:2]
        optional = list(node.optional_actions or [])
        optional.extend(event.secondary_objectives[:2])
        success = list(node.success_conditions or []) or list(event.success_conditions[:3])
        failure = list(node.failure_conditions or []) or list(event.failure_conditions[:3])
        enriched.append(
            node.model_copy(
                update={
                    "player_objective": node.player_objective or event.immediate_goal,
                    "survival_goal": node.survival_goal or event.survival_goal,
                    "objective_type": node.objective_type or event.objective_type,
                    "objective_target": node.objective_target or event.objective_target,
                    "mission_deadline": node.mission_deadline or event.time_pressure,
                    "recommended_actions": legacy._dedupe(
                        list(node.recommended_actions or []) + list(event.suggested_opening_actions)
                    )[:4],
                    "mandatory_actions": legacy._dedupe(mandatory)[:3],
                    "optional_actions": legacy._dedupe(optional)[:4],
                    "active_npcs": legacy._dedupe(list(node.active_npcs or []) + list(event.spawn_npcs or []))[:6],
                    "unlockable_npcs": legacy._dedupe(
                        list(node.unlockable_npcs or []) + list(event.unlockable_npcs or [])
                    )[:6],
                    "success_conditions": legacy._dedupe(success)[:4],
                    "failure_conditions": legacy._dedupe(failure)[:4],
                    "danger_level": node.danger_level or ("high" if event.objective_type in {"kill_target", "stop_ritual"} else "medium"),
                    "public_channel_context": legacy._dedupe(
                        list(node.public_channel_context or []) + list(event.public_channel_seed or [])
                    )[:4],
                    "private_chat_candidates": legacy._dedupe(
                        list(node.private_chat_candidates or []) + list(event.spawn_npcs or [])
                    )[:5],
                }
            )
        )
    return enriched


async def _synthesize_global_knowledge(title: str, condensed: CondensedArtifact) -> dict[str, Any]:
    chunk_dicts = _chunk_dicts(condensed.chunk_summaries)
    hierarchy_cards = _serialize_hierarchy_for_global(condensed)
    synthesis_cards = hierarchy_cards + chunk_dicts[:18]
    base_payload, world_payload, power_payload, character_payload = await asyncio.gather(
        legacy._synthesize_global_knowledge_v2(title, synthesis_cards),
        legacy._synthesize_world_background_v3(title, synthesis_cards),
        _synthesize_power_system_clean(title, condensed.chunk_summaries),
        _synthesize_character_roster(title, condensed.chunk_summaries),
    )
    merged = dict(base_payload if isinstance(base_payload, dict) else {})
    merged["_hierarchy"] = hierarchy_cards
    if isinstance(world_payload, dict):
        merged["world"] = world_payload.get("world", {})
    if isinstance(power_payload, dict):
        merged["power_system"] = power_payload.get("power_system", {})
    if isinstance(character_payload, dict):
        merged["characters"] = character_payload.get("characters", [])
    return merged


def synthesize_global_knowledge_sync(
    title: str,
    condensed: CondensedArtifact,
    progress_callback: ProgressCallback | None = None,
) -> dict[str, Any]:
    if progress_callback:
        progress_callback({"stage": "global-synthesis", "done": 0, "total": 1, "message": "开始汇总全书知识结构"})
    payload = _run_sync(_synthesize_global_knowledge(title, condensed))
    if progress_callback:
        progress_callback({"stage": "global-synthesis", "done": 1, "total": 1, "message": "全书知识结构汇总完成"})
    return payload


def _run_sync(coro: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    result: dict[str, Any] = {}
    error: dict[str, BaseException] = {}

    def runner() -> None:
        try:
            result["value"] = asyncio.run(coro)
        except BaseException as exc:  # pragma: no cover
            error["value"] = exc

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    thread.join()
    if "value" in error:
        raise error["value"]
    return result.get("value")


def _append_hierarchy_rag_chunks(
    rag_chunks: list[RagChunk],
    batch_summaries: Sequence[BatchSummary],
    stage_summaries: Sequence[StageSummary],
) -> list[RagChunk]:
    merged = list(rag_chunks)
    existing_ids = {chunk.chunk_id for chunk in merged}

    for batch in batch_summaries:
        chunk_id = f"batch::{batch.batch_id}"
        if chunk_id in existing_ids:
            continue
        text = "\n".join(
            part
            for part in [
                batch.summary,
                batch.story_progress,
                "；".join(batch.key_events[:4]),
                "；".join(batch.power_facts[:4]),
            ]
            if part
        )
        merged.append(
            RagChunk(
                chunk_id=chunk_id,
                text=text,
                tags=list(dict.fromkeys(["batch_summary", batch.story_stage, *batch.tags]))[:10],
                character_refs=batch.active_characters[:8],
                location_refs=batch.present_locations[:6],
                canonical_entities=batch.active_characters[:8],
                chapter_range=" / ".join(batch.chapter_ranges[:2]),
                visibility="mixed",
                usable_for=["opening", "npc_public", "action_validation", "lore_lookup"],
                source_type="batch_summary",
                style_weight=2,
            )
        )
        existing_ids.add(chunk_id)

    for stage in stage_summaries:
        chunk_id = f"stage::{stage.stage_id}"
        if chunk_id in existing_ids:
            continue
        text = "\n".join(
            part
            for part in [
                stage.summary,
                stage.story_progress,
                "；".join(stage.key_conflicts[:4]),
                "；".join(stage.power_progression[:4]),
                "；".join(stage.faction_movements[:4]),
            ]
            if part
        )
        merged.append(
            RagChunk(
                chunk_id=chunk_id,
                text=text,
                tags=list(dict.fromkeys(["stage_summary", stage.stage, *stage.tags]))[:10],
                character_refs=stage.focal_characters[:8],
                location_refs=stage.focal_locations[:6],
                canonical_entities=stage.focal_characters[:8],
                visibility="mixed",
                usable_for=["opening", "npc_public", "npc_private", "lore_lookup"],
                source_type="stage_summary",
                style_weight=3,
            )
        )
        existing_ids.add(chunk_id)

    return merged


def build_novel_knowledge_from_payload(
    novel_id: str,
    title: str,
    condensed: CondensedArtifact,
    synthesis_payload: dict[str, Any],
    *,
    source_path: str = "",
    original_text: str = "",
) -> NovelKnowledge:
    condensed = _ensure_hierarchical_layers(title, condensed)
    chunk_summary_dicts = [item.model_dump() for item in condensed.chunk_summaries]
    synthesis_payload["_chunk_summaries"] = chunk_summary_dicts
    synthesis_payload["_batch_summaries"] = [item.model_dump() for item in condensed.batch_summaries]
    synthesis_payload["_stage_summaries"] = [item.model_dump() for item in condensed.stage_summaries]
    original_text = legacy._ensure_chunk_raw_excerpts(condensed.chunk_summaries, source_path=source_path, original_text=original_text)

    characters = _build_characters_pipeline(synthesis_payload)
    power_system = _build_power_spec_pipeline(synthesis_payload, characters)
    timeline: list[TimelineEvent] = legacy._build_timeline(synthesis_payload)
    world: WorldSpec = legacy._build_world_spec_v3(synthesis_payload, condensed, characters)
    factions: list[FactionCard] = legacy._build_factions(synthesis_payload)
    locations: list[LocationCard] = legacy._build_locations(synthesis_payload)
    base_event_templates = legacy._build_event_templates_v3(synthesis_payload, timeline, power_system)
    event_templates = _enrich_event_templates_goal_model(base_event_templates, condensed.chunk_summaries)
    base_game_nodes: list[GameNode] = legacy._build_game_nodes_v3(synthesis_payload, event_templates, characters)
    game_nodes = _enrich_game_nodes_goal_model(base_game_nodes, event_templates)
    event_windows = _build_event_windows(condensed, event_templates, game_nodes)
    event_history_graph = _build_event_history_graph(event_templates, event_windows, timeline)
    rag_chunks: list[RagChunk] = legacy._build_rag_chunks_v2(condensed.chunk_summaries, characters, factions, locations, event_templates)
    rag_chunks = _append_hierarchy_rag_chunks(rag_chunks, condensed.batch_summaries, condensed.stage_summaries)
    world_graph = _build_world_graph(
        characters=characters,
        factions=factions,
        locations=locations,
        event_templates=event_templates,
        timeline=timeline,
        power_system=power_system,
    )
    layered_rag = _build_layered_rag_index(
        rag_chunks=rag_chunks,
        characters=characters,
        factions=factions,
        locations=locations,
        event_templates=event_templates,
        game_nodes=game_nodes,
        power_system=power_system,
        batch_summaries=condensed.batch_summaries,
        stage_summaries=condensed.stage_summaries,
        event_windows=event_windows,
    )

    original_word_count = legacy._token_count(original_text) if original_text else 0
    condensed_word_count = legacy._token_count(condensed.condensed_text)
    compression_ratio = round((condensed_word_count / original_word_count), 4) if original_word_count else 0.0

    condensed.synopsis = legacy._safe_str(synthesis_payload.get("synopsis"), 1200) or condensed.synopsis
    condensed.background_digest = legacy._safe_str(synthesis_payload.get("background_digest"), 2400) or condensed.background_digest
    condensed.narrative_digest = legacy._safe_str(synthesis_payload.get("narrative_digest"), 2400) or condensed.narrative_digest
    condensed.salient_terms = legacy._safe_list(synthesis_payload.get("salient_terms"), 80) or condensed.salient_terms

    return NovelKnowledge(
        novel_id=novel_id,
        title=title,
        source=SourceMetadata(
            source_path=source_path,
            original_word_count=original_word_count,
            condensed_word_count=condensed_word_count,
            compression_ratio=compression_ratio,
            generated_at=datetime.now().isoformat(timespec="seconds"),
            chapter_count=len(condensed.chapters),
            chunk_count=len(condensed.chunk_summaries),
            preprocessing_mode="chapter_fact_event_game_pipeline_v1",
        ),
        condensed=condensed,
        world=world,
        power_system=power_system,
        timeline=timeline,
        characters=characters,
        factions=factions,
        locations=locations,
        event_templates=event_templates,
        game_nodes=game_nodes,
        event_windows=event_windows,
        event_history_graph=event_history_graph,
        rag_chunks=rag_chunks,
        world_graph=world_graph,
        layered_rag=layered_rag,
    )


async def condense_novel_text(
    text: str,
    *,
    title: str = "",
    target_words: int = DEFAULT_TARGET_WORDS,
    chapters_per_chunk: int = DEFAULT_CHAPTERS_PER_CHUNK,
    max_chars_per_chunk: int = DEFAULT_MAX_CHARS_PER_CHUNK,
) -> CondensedArtifact:
    if not llm_client.is_ready():
        raise RuntimeError("LLM is required for chapter-based novel preprocessing, but no active provider key is configured.")
    chapters, bundles = prepare_chunk_bundles(
        text,
        chapters_per_chunk=chapters_per_chunk,
        max_chars_per_chunk=max_chars_per_chunk,
    )
    chunk_summaries = summarize_chunks_threaded(title or "未命名小说", bundles)
    return build_condensed_artifact(chapters, chunk_summaries, target_words=target_words)


async def build_novel_knowledge(
    novel_id: str,
    title: str,
    condensed: CondensedArtifact,
    *,
    source_path: str = "",
    original_text: str = "",
) -> NovelKnowledge:
    synthesis_payload = await _synthesize_global_knowledge(title, condensed.chunk_summaries)
    return build_novel_knowledge_from_payload(
        novel_id=novel_id,
        title=title,
        condensed=condensed,
        synthesis_payload=synthesis_payload,
        source_path=source_path,
        original_text=original_text,
    )


async def preprocess_novel_text(
    novel_id: str,
    title: str,
    text: str,
    target_words: int = DEFAULT_TARGET_WORDS,
    chapters_per_chunk: int = DEFAULT_CHAPTERS_PER_CHUNK,
    max_chars_per_chunk: int = DEFAULT_MAX_CHARS_PER_CHUNK,
) -> NovelKnowledge:
    condensed = await condense_novel_text(
        text,
        title=title,
        target_words=target_words,
        chapters_per_chunk=chapters_per_chunk,
        max_chars_per_chunk=max_chars_per_chunk,
    )
    return await build_novel_knowledge(
        novel_id=novel_id,
        title=title,
        condensed=condensed,
        original_text=text,
    )


async def preprocess_novel_file(
    novel_id: str,
    title: str,
    book_path: str,
    target_words: int = DEFAULT_TARGET_WORDS,
    output_path: str | None = None,
    chapters_per_chunk: int = DEFAULT_CHAPTERS_PER_CHUNK,
    max_chars_per_chunk: int = DEFAULT_MAX_CHARS_PER_CHUNK,
) -> NovelKnowledge:
    raw = read_text_with_fallback(book_path)
    condensed = await condense_novel_text(
        raw,
        title=title,
        target_words=target_words,
        chapters_per_chunk=chapters_per_chunk,
        max_chars_per_chunk=max_chars_per_chunk,
    )
    knowledge = await build_novel_knowledge(
        novel_id=novel_id,
        title=title,
        condensed=condensed,
        source_path=str(book_path),
        original_text=raw,
    )
    if output_path:
        Path(output_path).write_text(json.dumps(knowledge.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8")
    return knowledge


def preprocess_novel_text_sync(
    novel_id: str,
    title: str,
    text: str,
    target_words: int = DEFAULT_TARGET_WORDS,
    chapters_per_chunk: int = DEFAULT_CHAPTERS_PER_CHUNK,
    max_chars_per_chunk: int = DEFAULT_MAX_CHARS_PER_CHUNK,
) -> NovelKnowledge:
    return _run_sync(
        preprocess_novel_text(
            novel_id=novel_id,
            title=title,
            text=text,
            target_words=target_words,
            chapters_per_chunk=chapters_per_chunk,
            max_chars_per_chunk=max_chars_per_chunk,
        )
    )


def preprocess_novel_file_sync(
    novel_id: str,
    title: str,
    book_path: str,
    target_words: int = DEFAULT_TARGET_WORDS,
    output_path: str | None = None,
    chapters_per_chunk: int = DEFAULT_CHAPTERS_PER_CHUNK,
    max_chars_per_chunk: int = DEFAULT_MAX_CHARS_PER_CHUNK,
) -> NovelKnowledge:
    return _run_sync(
        preprocess_novel_file(
            novel_id=novel_id,
            title=title,
            book_path=book_path,
            target_words=target_words,
            output_path=output_path,
            chapters_per_chunk=chapters_per_chunk,
            max_chars_per_chunk=max_chars_per_chunk,
        )
    )


async def _synthesize_global_knowledge(title: str, condensed: CondensedArtifact) -> dict[str, Any]:
    condensed = _ensure_hierarchical_layers(title, condensed)
    chunk_dicts = _chunk_dicts(condensed.chunk_summaries)
    hierarchy_cards = _serialize_hierarchy_for_global(condensed)
    synthesis_cards = hierarchy_cards + chunk_dicts[:18]
    base_payload, world_payload, power_payload, character_payload = await asyncio.gather(
        legacy._synthesize_global_knowledge_v2(title, synthesis_cards),
        legacy._synthesize_world_background_v3(title, synthesis_cards),
        _synthesize_power_system_clean(title, condensed.chunk_summaries),
        _synthesize_character_roster(title, condensed.chunk_summaries),
    )
    merged = dict(base_payload if isinstance(base_payload, dict) else {})
    merged["_hierarchy"] = hierarchy_cards
    if isinstance(world_payload, dict):
        merged["world"] = world_payload.get("world", {})
    if isinstance(power_payload, dict):
        merged["power_system"] = power_payload.get("power_system", {})
    if isinstance(character_payload, dict):
        merged["characters"] = character_payload.get("characters", [])
    return merged


def synthesize_global_knowledge_sync(
    title: str,
    condensed: CondensedArtifact,
    progress_callback: ProgressCallback | None = None,
) -> dict[str, Any]:
    condensed = _ensure_hierarchical_layers(title, condensed, progress_callback=progress_callback)
    if progress_callback:
        progress_callback({"stage": "global-synthesis", "done": 0, "total": 1, "message": "building global synthesis from chunk/batch/stage layers"})
    payload = _run_sync(_synthesize_global_knowledge(title, condensed))
    if progress_callback:
        progress_callback({"stage": "global-synthesis", "done": 1, "total": 1, "message": "global synthesis complete"})
    return payload


async def condense_novel_text(
    text: str,
    *,
    title: str = "",
    target_words: int = DEFAULT_TARGET_WORDS,
    chapters_per_chunk: int = DEFAULT_CHAPTERS_PER_CHUNK,
    max_chars_per_chunk: int = DEFAULT_MAX_CHARS_PER_CHUNK,
) -> CondensedArtifact:
    if not llm_client.is_ready():
        raise RuntimeError("LLM is required for chapter-based novel preprocessing, but no active provider key is configured.")
    chapters, bundles = prepare_chunk_bundles(
        text,
        chapters_per_chunk=chapters_per_chunk,
        max_chars_per_chunk=max_chars_per_chunk,
    )
    chunk_summaries = summarize_chunks_threaded(title or "novel", bundles)
    condensed = build_condensed_artifact(chapters, chunk_summaries, target_words=target_words)
    return _ensure_hierarchical_layers(title or "novel", condensed)


async def build_novel_knowledge(
    novel_id: str,
    title: str,
    condensed: CondensedArtifact,
    *,
    source_path: str = "",
    original_text: str = "",
) -> NovelKnowledge:
    condensed = _ensure_hierarchical_layers(title, condensed)
    synthesis_payload = await _synthesize_global_knowledge(title, condensed)
    return build_novel_knowledge_from_payload(
        novel_id=novel_id,
        title=title,
        condensed=condensed,
        synthesis_payload=synthesis_payload,
        source_path=source_path,
        original_text=original_text,
    )


__all__ = [
    "DEFAULT_CHAPTERS_PER_CHUNK",
    "DEFAULT_MAX_CHARS_PER_CHUNK",
    "DEFAULT_SUMMARY_WORKERS",
    "DEFAULT_TARGET_WORDS",
    "ProgressCallback",
    "ChunkPersistCallback",
    "read_text_with_fallback",
    "prepare_chunk_bundles",
    "build_condensed_artifact",
    "split_novel_into_chapters",
    "group_chapters_into_chunks",
    "summarize_chunk_async",
    "summarize_chunk_sync",
    "summarize_chunks_threaded",
    "synthesize_global_knowledge_sync",
    "build_novel_knowledge_from_payload",
    "condense_novel_text",
    "build_novel_knowledge",
    "preprocess_novel_text",
    "preprocess_novel_file",
    "preprocess_novel_text_sync",
    "preprocess_novel_file_sync",
]

# Final overrides appended below.
_base_build_world_graph_impl = _build_world_graph


def _json_blob(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def _chunk_cards_for_character_pipeline(chunk_summaries: Sequence[Any], limit: int = 24) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    for item in _chunk_dicts(chunk_summaries)[:limit]:
        cards.append(
            {
                "chunk_id": item.get("chunk_id"),
                "chapter_range": item.get("chapter_range"),
                "summary": legacy._safe_str(item.get("summary"), 240),
                "story_progress": legacy._safe_str(item.get("story_progress"), 180),
                "character_facts": legacy._safe_list(item.get("character_facts"), 10),
                "active_characters": legacy._safe_list(item.get("active_characters"), 8),
                "key_events": legacy._safe_list(item.get("key_events"), 6),
                "public_facts": legacy._safe_list(item.get("public_facts"), 6),
                "hidden_facts": legacy._safe_list(item.get("hidden_facts"), 6),
                "private_channel_hooks": legacy._safe_list(item.get("private_channel_hooks"), 5),
                "public_channel_hooks": legacy._safe_list(item.get("public_channel_hooks"), 5),
                "present_locations": legacy._safe_list(item.get("present_locations"), 4),
            }
        )
    return cards


def _chunk_cards_for_power_pipeline(chunk_summaries: Sequence[Any], limit: int = 24) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    for item in _chunk_dicts(chunk_summaries)[:limit]:
        cards.append(
            {
                "chunk_id": item.get("chunk_id"),
                "chapter_range": item.get("chapter_range"),
                "summary": legacy._safe_str(item.get("summary"), 220),
                "story_progress": legacy._safe_str(item.get("story_progress"), 180),
                "power_facts": legacy._safe_list(item.get("power_facts"), 12),
                "visible_items": legacy._safe_list(item.get("visible_items"), 8),
                "abilities_used": legacy._safe_list(item.get("abilities_used"), 8),
                "character_facts": legacy._safe_list(item.get("character_facts"), 8),
                "key_events": legacy._safe_list(item.get("key_events"), 6),
                "present_locations": legacy._safe_list(item.get("present_locations"), 4),
            }
        )
    return cards


async def _synthesize_power_foundation_v3(title: str, chunk_summaries: Sequence[Any]) -> dict[str, Any]:
    prompt = f"""
你是小说知识库构建器，当前任务是“力量体系第一阶段抽取”。
请根据下面的分块事实，提炼这本小说的正式力量体系骨架。优先抽取原著中真实存在的正式境界、序列、职业路径、修炼体系、常见资源与武器。

要求：
1. 只输出严格 JSON，不要解释。
2. realm_order 必须尽量按从低到高排序，不要把明显不同体系硬拼在一起。
3. 如果存在多条职业、途径或修炼路径，写入 paths。
4. overview 需要概括体系本质、晋升方式、主要风险，建议 220-500 字。
5. 不要编造没有证据的细节；拿不准的字段可以留空，但尽量补齐体系名、境界顺序、资源、武器、规则。

返回 JSON：
{{
  "power_system": {{
    "system_name": "",
    "overview": "",
    "realm_order": ["..."],
    "realm_aliases": {{}},
    "paths": [
      {{
        "name": "",
        "alias": ["..."],
        "overview": "",
        "core_professions": ["..."],
        "realm_order": ["..."],
        "realm_explanations": {{}},
        "signature_abilities": ["..."],
        "risk_notes": ["..."],
        "signature_items": ["..."]
      }}
    ],
    "advancement_signals": ["..."],
    "common_weapons": ["..."],
    "special_resources": ["..."],
    "resource_types": ["..."],
    "risk_notes": ["..."],
    "system_rules": ["..."]
  }}
}}

小说：{title}
分块事实：
{_json_blob(_chunk_cards_for_power_pipeline(chunk_summaries))}
""".strip()
    return await legacy._generate_json(
        prompt,
        legacy.POWER_SYNTHESIS_FALLBACK,
        max_output_tokens=max(1800, model_config_service.max_output_tokens()),
    )


async def _synthesize_power_realm_details_v3(
    title: str,
    foundation_payload: dict[str, Any],
    chunk_summaries: Sequence[Any],
) -> dict[str, Any]:
    prompt = f"""
你是小说知识库构建器，当前任务是“力量体系第二阶段细化”。
你会拿到力量体系骨架和分块事实，请补全每个正式层级与路径的详细说明。

要求：
1. 只输出严格 JSON。
2. realms 中每个层级都尽量补全 description、advancement_requirements、common_representatives、combat_expectation、social_status、signature_items、path_name、profession_tags。
3. common_representatives 优先填原著角色名。
4. realm_explanations 需要覆盖主要层级。
5. allowed_common_weapons_by_realm 要尽量按层级给出常见兵器、法宝或资源媒介。
6. 如果多路径体系存在，尽量把 realms 关联到对应 path_name。

返回 JSON：
{{
  "power_system": {{
    "realms": [
      {{
        "rank": 1,
        "name": "",
        "description": "",
        "advancement_requirements": ["..."],
        "common_representatives": ["..."],
        "combat_expectation": "",
        "social_status": "",
        "signature_items": ["..."],
        "path_name": "",
        "profession_tags": ["..."]
      }}
    ],
    "realm_explanations": {{}},
    "allowed_common_weapons_by_realm": {{}},
    "cross_world_adapter": []
  }}
}}

小说：{title}
力量体系骨架：
{_json_blob(foundation_payload.get("power_system", {}))}

分块事实：
{_json_blob(_chunk_cards_for_power_pipeline(chunk_summaries))}
""".strip()
    return await legacy._generate_json(
        prompt,
        legacy.POWER_SYNTHESIS_FALLBACK,
        max_output_tokens=max(2200, model_config_service.max_output_tokens()),
    )


async def _synthesize_power_system_clean(title: str, chunk_summaries: Sequence[Any]) -> dict[str, Any]:
    foundation = await _synthesize_power_foundation_v3(title, chunk_summaries)
    details = await _synthesize_power_realm_details_v3(title, foundation, chunk_summaries)
    merged = dict(legacy.POWER_SYNTHESIS_FALLBACK)
    merged["power_system"] = dict(legacy.POWER_SYNTHESIS_FALLBACK.get("power_system", {}))
    for payload in (foundation, details):
        if not isinstance(payload, dict):
            continue
        section = payload.get("power_system", {})
        if not isinstance(section, dict):
            continue
        for key, value in section.items():
            if value in (None, "", [], {}):
                continue
            merged["power_system"][key] = value
    return merged


async def _synthesize_character_foundation_v3(title: str, chunk_summaries: Sequence[Any]) -> dict[str, Any]:
    prompt = f"""
你是小说知识库构建器，当前任务是“角色卡第一阶段抽取”。
请从分块事实中抽取真正重要、可用于游戏的角色基础卡。角色必须是原著人物，不要把整句描述当作名字。

要求：
1. 只输出严格 JSON。
2. 角色最多 18 个，优先主角、关键反派、当前事件高频人物、强者、组织核心人物。
3. name 必须是规范人物名；aliases 只写马甲、别名、称号，不要写长句。
4. level / canonical_power 必须尽量使用原著正式境界、序列、职业或战力标签。
5. detailed_background 需要讲清角色来历、立场、能力定位，建议 120-260 字。
6. 允许留空，但尽量填 identity / faction / role / goals / current_status / signature_items / event_presence。

返回 JSON：
{{
  "characters": [
    {{
      "name": "",
      "aliases": ["..."],
      "identity": "",
      "faction": "",
      "level": "",
      "canonical_power": "",
      "detailed_background": "",
      "current_status": "",
      "role": "",
      "personality": "",
      "goals": ["..."],
      "first_impression": "",
      "public_image": "",
      "signature_items": ["..."],
      "event_presence": ["..."]
    }}
  ]
}}

小说：{title}
分块事实：
{_json_blob(_chunk_cards_for_character_pipeline(chunk_summaries))}
""".strip()
    return await legacy._generate_json(
        prompt,
        CHARACTER_SYNTHESIS_FALLBACK,
        max_output_tokens=max(2200, model_config_service.max_output_tokens()),
    )


async def _synthesize_character_knowledge_v3(
    title: str,
    foundation_payload: dict[str, Any],
    chunk_summaries: Sequence[Any],
) -> dict[str, Any]:
    prompt = f"""
你是小说知识库构建器，当前任务是“角色卡第二阶段细化”。
你会拿到角色基础卡和分块事实，请补完角色的知识边界、关系、说话风格和事件目标。

要求：
1. 只输出严格 JSON。
2. 角色名必须沿用基础卡里的 name，不要改名。
3. 重点补全 relationships、speech_style、public_chat_style、private_chat_style、hidden_traits、knowledge_scope、secret_knowledge、default_attitude_to_player_roles、event_goals、trigger_lines。
4. knowledge_scope 写角色公开或正常能掌握的事实；secret_knowledge 写只有深入接触才知道的秘密。
5. relationships 只保留关键关系，relation 必须简洁明确。

返回 JSON：
{{
  "characters": [
    {{
      "name": "",
      "relationships": [{{"target": "", "relation": ""}}],
      "speech_style": "",
      "public_chat_style": "",
      "private_chat_style": "",
      "hidden_traits": ["..."],
      "knowledge_scope": ["..."],
      "secret_knowledge": ["..."],
      "default_attitude_to_player_roles": {{}},
      "event_goals": {{}},
      "trigger_lines": ["..."]
    }}
  ]
}}

小说：{title}
角色基础卡：
{_json_blob(foundation_payload.get("characters", []))}

分块事实：
{_json_blob(_chunk_cards_for_character_pipeline(chunk_summaries))}
""".strip()
    return await legacy._generate_json(
        prompt,
        CHARACTER_SYNTHESIS_FALLBACK,
        max_output_tokens=max(2200, model_config_service.max_output_tokens()),
    )


def _merge_character_stage_payloads(*payloads: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, dict[str, Any]] = {}
    for payload in payloads:
        if not isinstance(payload, dict):
            continue
        for raw in payload.get("characters", []) if isinstance(payload.get("characters"), list) else []:
            if not isinstance(raw, dict):
                continue
            raw_name = legacy._safe_str(raw.get("name"), 80)
            name = legacy._normalize_character_name_v2(raw_name, raw_name)
            if not name:
                continue
            current = merged.setdefault(name, {"name": name})
            for key, value in raw.items():
                if key == "name" or value in (None, "", [], {}):
                    continue
                existing = current.get(key)
                if isinstance(value, list):
                    base_list = existing if isinstance(existing, list) else []
                    if value and isinstance(value[0], dict):
                        if not base_list:
                            current[key] = value[:]
                    else:
                        current[key] = list(dict.fromkeys(base_list + value))[:12]
                elif isinstance(value, dict):
                    base_dict = existing if isinstance(existing, dict) else {}
                    merged_dict = dict(base_dict)
                    for sub_key, sub_value in value.items():
                        if sub_value in (None, "", [], {}):
                            continue
                        if isinstance(sub_value, list):
                            merged_dict[str(sub_key)] = list(dict.fromkeys((merged_dict.get(str(sub_key)) or []) + sub_value))[:10]
                        elif not merged_dict.get(str(sub_key)):
                            merged_dict[str(sub_key)] = sub_value
                    current[key] = merged_dict
                elif not existing:
                    current[key] = value
    return {"characters": list(merged.values())}


async def _synthesize_character_roster(title: str, chunk_summaries: Sequence[Any]) -> dict[str, Any]:
    foundation = await _synthesize_character_foundation_v3(title, chunk_summaries)
    details = await _synthesize_character_knowledge_v3(title, foundation, chunk_summaries)
    return _merge_character_stage_payloads(foundation, details)


def _character_aliases(card: CharacterCard) -> list[str]:
    aliases = [card.name] + list(card.aliases)
    cleaned: list[str] = []
    for alias in aliases:
        normalized = legacy._normalize_character_name_v2(alias, alias).strip()
        if normalized and normalized not in cleaned:
            cleaned.append(normalized)
    return cleaned


def _character_chunk_evidence(card: CharacterCard, chunk_dicts: Sequence[dict[str, Any]]) -> list[str]:
    aliases = _character_aliases(card)
    evidence: list[str] = []
    for item in chunk_dicts:
        haystacks = [
            legacy._safe_str(item.get("summary"), 280),
            legacy._safe_str(item.get("story_progress"), 220),
            "\n".join(legacy._safe_list(item.get("character_facts"), 12)),
            "\n".join(legacy._safe_list(item.get("public_facts"), 10)),
            "\n".join(legacy._safe_list(item.get("hidden_facts"), 10)),
            "\n".join(legacy._safe_list(item.get("key_events"), 10)),
            "\n".join(legacy._safe_list(item.get("private_channel_hooks"), 8)),
        ]
        joined = "\n".join(part for part in haystacks if part)
        if joined and any(alias and alias in joined for alias in aliases):
            evidence.append(joined)
        if len(evidence) >= 8:
            break
    return evidence


def _enrich_character_card_from_evidence(card: CharacterCard, evidence: Sequence[str]) -> CharacterCard:
    if not evidence:
        return card
    joined = "\n".join(evidence)
    inferred_level = legacy._infer_level_hint_v2(joined)
    if not card.level and inferred_level:
        card.level = inferred_level
    if not card.canonical_power and inferred_level:
        card.canonical_power = inferred_level
    if not card.detailed_background:
        card.detailed_background = legacy._shorten(evidence[0], 260)
    if not card.current_status:
        card.current_status = legacy._shorten(evidence[0], 160)
    if not card.personality and len(evidence) > 1:
        card.personality = legacy._shorten(evidence[1], 120)
    if not card.knowledge_scope:
        card.knowledge_scope = [legacy._shorten(text, 80) for text in evidence[:3]]
    if not card.trigger_lines:
        hooks = [legacy._shorten(text, 80) for text in evidence if "：" in text or "说" in text][:3]
        card.trigger_lines = hooks
    return card


def _build_characters_pipeline(payload: dict[str, Any]) -> list[CharacterCard]:
    items = payload.get("characters", []) if isinstance(payload.get("characters"), list) else []
    parsed: list[CharacterCard] = []
    for raw in items[:24]:
        if not isinstance(raw, dict):
            continue
        parsed.append(
            CharacterCard(
                name=legacy._normalize_character_name_v2(legacy._safe_str(raw.get("name"), 80), ""),
                aliases=legacy._safe_list(raw.get("aliases"), 8),
                identity=legacy._safe_str(raw.get("identity"), 220),
                faction=legacy._safe_str(raw.get("faction"), 80),
                level=legacy._safe_str(raw.get("level"), 80),
                canonical_power=legacy._safe_str(raw.get("canonical_power"), 80),
                detailed_background=legacy._safe_str(raw.get("detailed_background"), 320),
                current_status=legacy._safe_str(raw.get("current_status"), 180),
                role=legacy._safe_str(raw.get("role"), 80),
                personality=legacy._safe_str(raw.get("personality"), 160),
                goals=legacy._safe_list(raw.get("goals"), 8),
                relationships=_coerce_relations(raw.get("relationships")),
                speech_style=legacy._safe_str(raw.get("speech_style"), 160),
                public_chat_style=legacy._safe_str(raw.get("public_chat_style"), 160),
                private_chat_style=legacy._safe_str(raw.get("private_chat_style"), 160),
                first_impression=legacy._safe_str(raw.get("first_impression"), 160),
                public_image=legacy._safe_str(raw.get("public_image"), 160),
                hidden_traits=legacy._safe_list(raw.get("hidden_traits"), 8),
                signature_items=legacy._safe_list(raw.get("signature_items"), 8),
                knowledge_scope=legacy._safe_list(raw.get("knowledge_scope"), 10),
                secret_knowledge=legacy._safe_list(raw.get("secret_knowledge"), 8),
                default_attitude_to_player_roles=raw.get("default_attitude_to_player_roles", {}) if isinstance(raw.get("default_attitude_to_player_roles"), dict) else {},
                event_presence=legacy._safe_list(raw.get("event_presence"), 10),
                event_goals={str(key): legacy._safe_list(value, 8) for key, value in (raw.get("event_goals", {}) or {}).items()} if isinstance(raw.get("event_goals"), dict) else {},
                trigger_lines=legacy._safe_list(raw.get("trigger_lines"), 8),
            )
        )

    fallback = _fallback_character_cards_from_chunks(payload)
    merged = _merge_character_cards(parsed, fallback)
    chunk_dicts = payload.get("_chunk_summaries", []) if isinstance(payload.get("_chunk_summaries"), list) else []
    enriched = [_enrich_character_card_from_evidence(card, _character_chunk_evidence(card, chunk_dicts)) for card in merged]
    return _merge_character_cards(enriched, [])


def _power_evidence_map(chunk_dicts: Sequence[dict[str, Any]]) -> dict[str, list[str]]:
    evidence: dict[str, list[str]] = {}
    for item in chunk_dicts:
        lines = (
            legacy._safe_list(item.get("power_facts"), 12)
            + legacy._safe_list(item.get("character_facts"), 8)
            + legacy._safe_list(item.get("visible_items"), 8)
            + legacy._safe_list(item.get("abilities_used"), 8)
        )
        for line in lines:
            extracted = legacy._extract_power_keywords_from_text(line)
            for realm in extracted.get("realms", []):
                evidence.setdefault(realm, []).append(line)
            for resource in extracted.get("resources", []):
                evidence.setdefault(resource, []).append(line)
    return evidence


def _build_power_spec_pipeline(payload: dict[str, Any], characters: list[CharacterCard]) -> PowerSystemSpec:
    raw = payload.get("power_system", {}) if isinstance(payload.get("power_system"), dict) else {}
    spec = PowerSystemSpec(
        system_name=legacy._safe_str(raw.get("system_name"), 120),
        overview=legacy._safe_str(raw.get("overview"), 1600),
        realms=[],
        realm_order=legacy._safe_list(raw.get("realm_order"), 20),
        realm_explanations={str(key): legacy._safe_str(value, 240) for key, value in (raw.get("realm_explanations", {}) or {}).items()} if isinstance(raw.get("realm_explanations"), dict) else {},
        realm_aliases={str(key): legacy._safe_list(value, 10) for key, value in (raw.get("realm_aliases", {}) or {}).items()} if isinstance(raw.get("realm_aliases"), dict) else {},
        paths=[],
        advancement_signals=legacy._safe_list(raw.get("advancement_signals"), 12),
        common_weapons=legacy._safe_list(raw.get("common_weapons"), 12),
        special_resources=legacy._safe_list(raw.get("special_resources"), 12),
        resource_types=legacy._safe_list(raw.get("resource_types"), 12),
        allowed_common_weapons_by_realm={str(key): legacy._safe_list(value, 10) for key, value in (raw.get("allowed_common_weapons_by_realm", {}) or {}).items()} if isinstance(raw.get("allowed_common_weapons_by_realm"), dict) else {},
        risk_notes=legacy._safe_list(raw.get("risk_notes"), 12),
        system_rules=legacy._safe_list(raw.get("system_rules"), 12),
        cross_world_adapter=legacy._safe_list(raw.get("cross_world_adapter"), 12),
    )

    for index, item in enumerate(raw.get("realms", []) if isinstance(raw.get("realms"), list) else []):
        if not isinstance(item, dict):
            continue
        spec.realms.append(
            RealmLevel(
                rank=int(item.get("rank") or index + 1),
                name=legacy._safe_str(item.get("name"), 80),
                description=legacy._safe_str(item.get("description"), 260),
                advancement_requirements=legacy._safe_list(item.get("advancement_requirements"), 8),
                common_representatives=legacy._safe_list(item.get("common_representatives"), 8),
                combat_expectation=legacy._safe_str(item.get("combat_expectation"), 180),
                social_status=legacy._safe_str(item.get("social_status"), 120),
                signature_items=legacy._safe_list(item.get("signature_items"), 8),
                path_name=legacy._safe_str(item.get("path_name"), 80),
                profession_tags=legacy._safe_list(item.get("profession_tags"), 8),
            )
        )

    for item in raw.get("paths", []) if isinstance(raw.get("paths"), list) else []:
        if not isinstance(item, dict):
            continue
        name = legacy._safe_str(item.get("name"), 80)
        if not name:
            continue
        spec.paths.append(
            PowerPathSpec(
                name=name,
                alias=legacy._safe_list(item.get("alias"), 8),
                overview=legacy._safe_str(item.get("overview"), 280),
                core_professions=legacy._safe_list(item.get("core_professions"), 10),
                realm_order=legacy._safe_list(item.get("realm_order"), 20),
                realm_explanations={str(key): legacy._safe_str(value, 240) for key, value in (item.get("realm_explanations", {}) or {}).items()} if isinstance(item.get("realm_explanations"), dict) else {},
                signature_abilities=legacy._safe_list(item.get("signature_abilities"), 10),
                risk_notes=legacy._safe_list(item.get("risk_notes"), 10),
                signature_items=legacy._safe_list(item.get("signature_items"), 10),
            )
        )

    def is_realm_candidate(name: str) -> bool:
        candidate = legacy._safe_str(name, 80)
        if not candidate:
            return False
        blocked_tokens = [
            "武魂",
            "器武魂",
            "兽武魂",
            "魂环",
            "魂骨",
            "魂技",
            "魂导器",
            "暗器",
            "仙草",
        ]
        if any(token in candidate for token in blocked_tokens):
            return False
        if candidate in spec.common_weapons or candidate in spec.special_resources:
            return False
        if any(candidate == path.name for path in spec.paths):
            return False
        if any(candidate in path.core_professions for path in spec.paths):
            return False
        explicit_realm_markers = [
            "序列",
            "境",
            "阶",
            "品",
            "重",
            "层",
            "星",
            "级",
            "段",
            "魂士",
            "魂师",
            "大魂师",
            "魂尊",
            "魂宗",
            "魂王",
            "魂帝",
            "魂圣",
            "魂斗罗",
            "封号斗罗",
            "极限斗罗",
            "神官",
            "神祇",
        ]
        if any(marker in candidate for marker in explicit_realm_markers):
            return True
        level_hint = legacy._infer_level_hint_v2(candidate)
        return bool(level_hint and level_hint == candidate)

    spec.realms = [realm for realm in spec.realms if is_realm_candidate(realm.name)]
    spec.realm_order = [name for name in spec.realm_order if is_realm_candidate(name)]

    chunk_dicts = payload.get("_chunk_summaries", []) if isinstance(payload.get("_chunk_summaries"), list) else []
    power_evidence = _power_evidence_map(chunk_dicts)
    character_levels: list[str] = []
    for card in characters:
        for value in [card.level]:
            normalized = legacy._safe_str(value, 80)
            if normalized and normalized not in character_levels:
                character_levels.append(normalized)

    if not spec.realm_order:
        inferred: list[str] = []
        for value in character_levels:
            level_hint = legacy._infer_level_hint_v2(value)
            if level_hint and level_hint not in inferred:
                inferred.append(level_hint)
        for item in chunk_dicts:
            for line in legacy._safe_list(item.get("power_facts"), 12):
                for term in legacy._extract_power_keywords_from_text(line).get("realms", []):
                    if is_realm_candidate(term) and term not in inferred:
                        inferred.append(term)
        spec.realm_order = inferred[:20]

    if not spec.realms and spec.realm_order:
        spec.realms = [RealmLevel(rank=index + 1, name=name) for index, name in enumerate(spec.realm_order[:16])]
    elif spec.realms:
        normalized_realms: list[RealmLevel] = []
        seen_realm_names: set[str] = set()
        for realm in spec.realms:
            if not is_realm_candidate(realm.name) or realm.name in seen_realm_names:
                continue
            seen_realm_names.add(realm.name)
            normalized_realms.append(realm)
        spec.realms = normalized_realms[:16]
        if not spec.realm_order:
            spec.realm_order = [realm.name for realm in spec.realms]

    if not spec.overview:
        overview_parts = spec.system_rules[:4] + spec.advancement_signals[:3] + spec.realm_order[:4]
        if overview_parts:
            spec.overview = legacy._safe_str("；".join(overview_parts), 1200)

    if not spec.system_name:
        if any("序列" in name for name in spec.realm_order):
            spec.system_name = "序列与途径体系"
        elif any(any(token in name for token in ["炼气", "筑基", "金丹", "元婴", "化神", "大乘"]) for name in spec.realm_order):
            spec.system_name = "修真境界体系"
        elif spec.realm_order:
            spec.system_name = f"{spec.realm_order[0]}体系"

    merged_weapons = list(spec.common_weapons)
    merged_resources = list(spec.special_resources)
    for item in chunk_dicts:
        merged_weapons.extend(legacy._safe_list(item.get("visible_items"), 8))
        merged_resources.extend(legacy._safe_list(item.get("abilities_used"), 8))
    for card in characters:
        merged_weapons.extend(card.signature_items)
    spec.common_weapons = legacy._safe_list(merged_weapons, 12)
    spec.special_resources = legacy._safe_list(merged_resources, 12)

    for realm in spec.realms:
        if not realm.name:
            continue
        evidence_lines = power_evidence.get(realm.name, [])
        matching_characters = [card for card in characters if legacy._safe_str(card.level, 80) == realm.name]
        if not realm.description:
            realm.description = spec.realm_explanations.get(realm.name, "")
        if not realm.description and evidence_lines:
            realm.description = legacy._shorten("；".join(evidence_lines[:3]), 240)
        if not realm.advancement_requirements and evidence_lines:
            realm.advancement_requirements = [legacy._shorten(text, 80) for text in evidence_lines[:3]]
        if not realm.common_representatives:
            realm.common_representatives = [card.name for card in matching_characters[:6]]
        if not realm.signature_items:
            items: list[str] = []
            for card in matching_characters:
                items.extend(card.signature_items)
            items.extend(spec.allowed_common_weapons_by_realm.get(realm.name, []))
            realm.signature_items = legacy._safe_list(items, 8)
        if not realm.combat_expectation and evidence_lines:
            realm.combat_expectation = legacy._shorten(evidence_lines[0], 140)
        if not realm.social_status:
            if realm.common_representatives:
                realm.social_status = legacy._shorten(f"{realm.name}层级常见代表包括{'、'.join(realm.common_representatives[:3])}", 120)
            elif realm.rank <= 2:
                realm.social_status = legacy._shorten(f"{realm.name}通常属于体系中的高层强者", 120)
        if not realm.path_name:
            for path in spec.paths:
                if realm.name in path.realm_order:
                    realm.path_name = path.name
                    break
        if not realm.profession_tags and realm.path_name:
            matched_path = next((path for path in spec.paths if path.name == realm.path_name), None)
            if matched_path:
                realm.profession_tags = matched_path.core_professions[:6]
        if not spec.realm_explanations.get(realm.name) and realm.description:
            spec.realm_explanations[realm.name] = realm.description
        if realm.signature_items and not spec.allowed_common_weapons_by_realm.get(realm.name):
            spec.allowed_common_weapons_by_realm[realm.name] = realm.signature_items[:]

    if not spec.paths and spec.realm_order:
        grouped_paths: dict[str, list[str]] = {}
        for realm in spec.realms:
            if realm.path_name:
                grouped_paths.setdefault(realm.path_name, []).append(realm.name)
        for path_name, realm_names in grouped_paths.items():
            spec.paths.append(
                PowerPathSpec(
                    name=path_name,
                    core_professions=[tag for realm in spec.realms if realm.path_name == path_name for tag in realm.profession_tags][:8],
                    realm_order=realm_names,
                    realm_explanations={name: spec.realm_explanations.get(name, "") for name in realm_names if spec.realm_explanations.get(name)},
                    signature_items=[item for realm in spec.realms if realm.path_name == path_name for item in realm.signature_items][:10],
                )
                )

    return spec


def _canonical_character_alias_map(characters: Sequence[CharacterCard]) -> dict[str, str]:
    alias_map: dict[str, str] = {}
    for card in characters:
        for alias in _character_aliases(card):
            alias_map[alias] = card.name
            alias_map[alias.lower()] = card.name
    return alias_map


def _normalize_character_refs(names: Sequence[str], alias_map: dict[str, str]) -> list[str]:
    result: list[str] = []
    for name in names:
        normalized = legacy._normalize_character_name_v2(name, name)
        resolved = alias_map.get(normalized) or alias_map.get(normalized.lower()) or normalized
        if resolved and resolved not in result:
            result.append(resolved)
    return result


def _prepare_graph_inputs_v3(
    *,
    characters: list[CharacterCard],
    factions: list[FactionCard],
    locations: list[LocationCard],
    event_templates: list[Any],
    timeline: list[TimelineEvent],
    power_system: PowerSystemSpec,
) -> tuple[list[CharacterCard], list[FactionCard], list[LocationCard], list[Any], list[TimelineEvent], PowerSystemSpec]:
    prepared_characters = [card.model_copy(deep=True) for card in characters]
    prepared_factions = [faction.model_copy(deep=True) for faction in factions]
    prepared_locations = [location.model_copy(deep=True) for location in locations]
    prepared_events = [event.model_copy(deep=True) for event in event_templates]
    prepared_timeline = [item.model_copy(deep=True) for item in timeline]
    prepared_power = power_system.model_copy(deep=True)

    alias_map = _canonical_character_alias_map(prepared_characters)
    for card in prepared_characters:
        card.aliases = [alias for alias in _character_aliases(card) if alias != card.name][:8]

    for event in prepared_events:
        event.involved_characters = _normalize_character_refs(event.involved_characters, alias_map)
        event.spawn_npcs = _normalize_character_refs(event.spawn_npcs, alias_map)
        event.unlockable_npcs = _normalize_character_refs(event.unlockable_npcs, alias_map)

    for card in prepared_characters:
        if not card.event_presence:
            card.event_presence = [event.name for event in prepared_events if card.name in event.involved_characters][:8]
        if not card.faction:
            for faction in prepared_factions:
                if card.name in faction.core_members:
                    card.faction = faction.name
                    break
        if not card.relationships:
            peers: list[str] = []
            for event in prepared_events:
                if card.name in event.involved_characters:
                    peers.extend(name for name in event.involved_characters if name != card.name)
            card.relationships = [CharacterRelation(target=name, relation="共同卷入事件") for name in list(dict.fromkeys(peers))[:4]]

    for faction in prepared_factions:
        if not faction.core_members:
            faction.core_members = [card.name for card in prepared_characters if card.faction == faction.name][:8]

    for location in prepared_locations:
        if not location.related_events:
            location.related_events = [event.name for event in prepared_events if location.name in event.related_locations][:8]

    for realm in prepared_power.realms:
        if not realm.common_representatives:
            realm.common_representatives = [card.name for card in prepared_characters if realm.name in [card.level, card.canonical_power]][:6]
        if not realm.signature_items:
            items: list[str] = []
            for card in prepared_characters:
                if realm.name in [card.level, card.canonical_power]:
                    items.extend(card.signature_items)
            realm.signature_items = legacy._safe_list(items, 8)

    return prepared_characters, prepared_factions, prepared_locations, prepared_events, prepared_timeline, prepared_power


def _dedupe_graph(graph: WorldGraph) -> WorldGraph:
    node_map: dict[str, EntityNode] = {}
    for node in graph.nodes:
        if node.entity_id not in node_map:
            node_map[node.entity_id] = node
            continue
        existing = node_map[node.entity_id]
        if not existing.description and node.description:
            existing.description = node.description
        existing.aliases = list(dict.fromkeys(existing.aliases + node.aliases))[:12]
        merged_attrs = dict(existing.attributes)
        for key, value in node.attributes.items():
            if value and not merged_attrs.get(key):
                merged_attrs[key] = value
        existing.attributes = merged_attrs

    edge_map: dict[tuple[str, str, str], KnowledgeGraphEdge] = {}
    for edge in graph.edges:
        key = (edge.source_id, edge.relation, edge.target_id)
        if key not in edge_map:
            edge_map[key] = edge
            continue
        existing = edge_map[key]
        existing.weight = max(existing.weight, edge.weight)
        existing.evidence_chunk_ids = list(dict.fromkeys(existing.evidence_chunk_ids + edge.evidence_chunk_ids))[:12]

    graph.nodes = list(node_map.values())
    graph.edges = list(edge_map.values())
    return graph


def _enrich_world_graph_post_v3(
    graph: WorldGraph,
    *,
    characters: list[CharacterCard],
    factions: list[FactionCard],
    locations: list[LocationCard],
    event_templates: list[Any],
    timeline: list[TimelineEvent],
    power_system: PowerSystemSpec,
) -> WorldGraph:
    nodes = list(graph.nodes)
    edges = list(graph.edges)
    node_ids = {node.entity_id for node in nodes}

    def add_node(node: EntityNode) -> None:
        if node.entity_id not in node_ids:
            nodes.append(node)
            node_ids.add(node.entity_id)

    def add_edge(source_id: str, relation: str, target_id: str, evidence_chunk_ids: Sequence[str] | None = None) -> None:
        edges.append(
            KnowledgeGraphEdge(
                source_id=source_id,
                relation=relation,
                target_id=target_id,
                evidence_chunk_ids=list(evidence_chunk_ids or [])[:8],
            )
        )

    event_ids = {_make_entity_id("event", event.event_id or event.name): event for event in event_templates if getattr(event, "name", "")}

    for card in characters:
        character_id = _make_entity_id("character", card.name)
        for alias in card.aliases:
            alias_name = legacy._normalize_character_name_v2(alias, alias)
            if not alias_name:
                continue
            alias_id = _make_entity_id("alias", alias_name)
            add_node(
                EntityNode(
                    entity_id=alias_id,
                    entity_type="alias",
                    name=alias_name,
                    canonical_name=card.name,
                    description=f"{card.name}的别名",
                )
            )
            add_edge(alias_id, "ALIAS_OF", character_id)
            graph.alias_to_entity[alias_name.lower()] = character_id

    for path in power_system.paths:
        path_id = _make_entity_id("power_path", path.name)
        add_node(
            EntityNode(
                entity_id=path_id,
                entity_type="power_path",
                name=path.name,
                canonical_name=path.name,
                aliases=path.alias[:],
                description=path.overview,
            )
        )
        for realm_name in path.realm_order:
            realm_id = _make_entity_id("power_realm", realm_name)
            add_node(
                EntityNode(
                    entity_id=realm_id,
                    entity_type="power_realm",
                    name=realm_name,
                    canonical_name=realm_name,
                    description=power_system.realm_explanations.get(realm_name, ""),
                )
            )
            add_edge(path_id, "HAS_REALM", realm_id)

    for card in characters:
        character_id = _make_entity_id("character", card.name)
        for event in event_templates:
            event_id = _make_entity_id("event", event.event_id or event.name)
            if card.name in event.involved_characters or card.name in event.spawn_npcs:
                add_edge(event_id, "INVOLVES", character_id, getattr(event, "source_chunk_ids", []))
        if card.canonical_power or card.level:
            realm_name = card.canonical_power or card.level
            realm_id = _make_entity_id("power_realm", realm_name)
            add_node(
                EntityNode(
                    entity_id=realm_id,
                    entity_type="power_realm",
                    name=realm_name,
                    canonical_name=realm_name,
                    description=power_system.realm_explanations.get(realm_name, ""),
                )
            )
            add_edge(character_id, "AT_REALM", realm_id)
        for realm in power_system.realms:
            if card.canonical_power and realm.path_name and card.canonical_power == realm.name:
                add_edge(character_id, "ON_PATH", _make_entity_id("power_path", realm.path_name))

    previous_timeline_id = ""
    for index, item in enumerate(timeline):
        timeline_id = _make_entity_id("timeline", f"{index + 1}-{item.label}")
        add_node(
            EntityNode(
                entity_id=timeline_id,
                entity_type="timeline",
                name=item.label,
                canonical_name=item.label,
                description=item.summary,
                attributes={"stage": item.stage, "importance": item.importance},
            )
        )
        if previous_timeline_id:
            add_edge(previous_timeline_id, "BEFORE", timeline_id)
        previous_timeline_id = timeline_id
        for event_id, event in event_ids.items():
            if item.label and (item.label in event.name or item.label in getattr(event, "summary", "")):
                add_edge(timeline_id, "TRACKS", event_id, getattr(event, "source_chunk_ids", []))

    graph.nodes = nodes
    graph.edges = edges
    return _dedupe_graph(graph)


def _build_world_graph(
    *,
    characters: list[CharacterCard],
    factions: list[FactionCard],
    locations: list[LocationCard],
    event_templates: list[Any],
    timeline: list[TimelineEvent],
    power_system: PowerSystemSpec,
) -> WorldGraph:
    prepared = _prepare_graph_inputs_v3(
        characters=characters,
        factions=factions,
        locations=locations,
        event_templates=event_templates,
        timeline=timeline,
        power_system=power_system,
    )
    graph = _base_build_world_graph_impl(
        characters=prepared[0],
        factions=prepared[1],
        locations=prepared[2],
        event_templates=prepared[3],
        timeline=prepared[4],
        power_system=prepared[5],
    )
    return _enrich_world_graph_post_v3(
        graph,
        characters=prepared[0],
        factions=prepared[1],
        locations=prepared[2],
        event_templates=prepared[3],
        timeline=prepared[4],
        power_system=prepared[5],
    )


async def _synthesize_global_knowledge(title: str, condensed: CondensedArtifact) -> dict[str, Any]:
    condensed = _ensure_hierarchical_layers(title, condensed)
    chunk_dicts = _chunk_dicts(condensed.chunk_summaries)
    hierarchy_cards = _serialize_hierarchy_for_global(condensed)
    synthesis_cards = hierarchy_cards + chunk_dicts[:18]
    base_payload, world_payload, power_payload, character_payload = await asyncio.gather(
        legacy._synthesize_global_knowledge_v2(title, synthesis_cards),
        legacy._synthesize_world_background_v3(title, synthesis_cards),
        _synthesize_power_system_clean(title, condensed.chunk_summaries),
        _synthesize_character_roster(title, condensed.chunk_summaries),
    )
    merged = dict(base_payload if isinstance(base_payload, dict) else {})
    merged["_hierarchy"] = hierarchy_cards
    if isinstance(world_payload, dict):
        merged["world"] = world_payload.get("world", {})
    if isinstance(power_payload, dict):
        merged["power_system"] = power_payload.get("power_system", {})
    if isinstance(character_payload, dict):
        merged["characters"] = character_payload.get("characters", [])
    return merged
