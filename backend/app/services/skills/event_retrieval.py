from __future__ import annotations

from typing import Iterable, List

from app.models.schemas import EventTemplate, NovelKnowledge, RagChunk, SessionState
from app.runtime_logs import log_runtime
from app.services.rag import SimpleRAG
from app.services.skills.base import BaseAgentSkill, SkillExecutionContext


class EventRetrievalSkill(BaseAgentSkill):
    name = "event_retrieval"
    description = "Retrieve current-event source chunks and formatted context snippets for runtime agents."

    LAYER_BY_USAGE = {
        "opening": "original",
        "npc_public": "event",
        "npc_private": "character",
        "action_validation": "event",
        "lore_lookup": "world",
    }
    HIERARCHY_BY_USAGE = {
        "opening": ["chunk", "batch", "stage"],
        "npc_public": ["chunk", "batch"],
        "npc_private": ["chunk", "batch"],
        "action_validation": ["chunk", "batch", "stage"],
        "lore_lookup": ["stage", "batch", "chunk"],
    }

    def _format_chunk(self, chunk: RagChunk) -> str:
        refs: List[str] = []
        if chunk.character_refs:
            refs.append("人物:" + "、".join(chunk.character_refs[:3]))
        if chunk.location_refs:
            refs.append("地点:" + "、".join(chunk.location_refs[:2]))
        if chunk.event_refs:
            refs.append("事件:" + "、".join(chunk.event_refs[:2]))
        if chunk.chapter_range:
            refs.append("章节:" + chunk.chapter_range)
        header = f"[{' ; '.join(refs)}]\n" if refs else ""
        body = "知识摘要: " + (chunk.text or "")
        if chunk.raw_excerpt:
            body += "\n原文片段: " + chunk.raw_excerpt
        return header + body

    def retrieve_chunks(
        self,
        knowledge: NovelKnowledge,
        rag: SimpleRAG,
        *,
        query: str,
        top_k: int = 3,
        preferred_chunk_ids: Iterable[str] | None = None,
        usable_for: str | None = None,
        layer: str | None = None,
        hierarchy_layers: Iterable[str] | None = None,
        entity_refs: Iterable[str] | None = None,
        event_refs: Iterable[str] | None = None,
        location_refs: Iterable[str] | None = None,
        faction_refs: Iterable[str] | None = None,
        node_id: str | None = None,
    ) -> List[RagChunk]:
        preferred = [item for item in (preferred_chunk_ids or []) if item]
        hierarchy_layers = list(hierarchy_layers or self.HIERARCHY_BY_USAGE.get(usable_for or "", ["chunk"]))
        return rag.retrieve_chunks(
            query,
            top_k=top_k,
            layer=layer,
            hierarchy_layers=hierarchy_layers,
            preferred_chunk_ids=preferred,
            usable_for=usable_for,
            entity_refs=entity_refs,
            event_refs=event_refs,
            location_refs=location_refs,
            faction_refs=faction_refs,
            node_id=node_id,
        )

    def retrieve_context(
        self,
        knowledge: NovelKnowledge,
        rag: SimpleRAG,
        *,
        query: str,
        top_k: int = 3,
        preferred_chunk_ids: Iterable[str] | None = None,
        usable_for: str | None = None,
        layer: str | None = None,
        hierarchy_layers: Iterable[str] | None = None,
        entity_refs: Iterable[str] | None = None,
        event_refs: Iterable[str] | None = None,
        location_refs: Iterable[str] | None = None,
        faction_refs: Iterable[str] | None = None,
        node_id: str | None = None,
    ) -> List[str]:
        hierarchy_layers = list(hierarchy_layers or self.HIERARCHY_BY_USAGE.get(usable_for or "", ["chunk"]))
        return [
            self._format_chunk(chunk)
            for chunk in self.retrieve_chunks(
                knowledge,
                rag,
                query=query,
                top_k=top_k,
                preferred_chunk_ids=preferred_chunk_ids,
                usable_for=usable_for,
                layer=layer,
                hierarchy_layers=hierarchy_layers,
                entity_refs=entity_refs,
                event_refs=event_refs,
                location_refs=location_refs,
                faction_refs=faction_refs,
                node_id=node_id,
            )
        ]

    def source_chunk_ids_for_session(self, session: SessionState, event: EventTemplate) -> List[str]:
        ids: List[str] = []
        for block in getattr(session, "event_source_blocks", []) or []:
            if getattr(block, "chunk_id", "") and block.chunk_id not in ids:
                ids.append(block.chunk_id)
        for item in getattr(event, "source_chunk_ids", []) or []:
            if item and item not in ids:
                ids.append(item)
        return ids

    async def run(self, ctx: SkillExecutionContext, **kwargs):
        knowledge: NovelKnowledge = kwargs.get("knowledge") or ctx.knowledge
        rag: SimpleRAG = kwargs.get("rag") or ctx.rag
        session: SessionState | None = kwargs.get("session") or ctx.session
        event: EventTemplate | None = kwargs.get("event") or ctx.event
        query = kwargs.get("query") or ctx.query
        top_k = int(kwargs.get("top_k", 3))
        usable_for = kwargs.get("usable_for")
        layer = kwargs.get("layer") or self.LAYER_BY_USAGE.get(usable_for or "", "")
        hierarchy_layers = list(kwargs.get("hierarchy_layers") or self.HIERARCHY_BY_USAGE.get(usable_for or "", ["chunk"]))
        preferred_chunk_ids = list(kwargs.get("preferred_chunk_ids") or [])
        entity_refs = list(kwargs.get("entity_refs") or [])
        event_refs = list(kwargs.get("event_refs") or [])
        location_refs = list(kwargs.get("location_refs") or [])
        faction_refs = list(kwargs.get("faction_refs") or [])
        node_id = kwargs.get("node_id") or getattr(session, "current_node_id", "")
        if session is not None and event is not None and not preferred_chunk_ids:
            preferred_chunk_ids = self.source_chunk_ids_for_session(session, event)
        if event is not None and not event_refs:
            event_refs = [event.event_id, event.name]
            location_refs = location_refs or list(getattr(event, "related_locations", []) or [])
            entity_refs = entity_refs or list(getattr(event, "involved_characters", []) or [])
        chunks = self.retrieve_chunks(
            knowledge,
            rag,
            query=query,
            top_k=top_k,
            preferred_chunk_ids=preferred_chunk_ids,
            usable_for=usable_for,
            layer=layer,
            hierarchy_layers=hierarchy_layers,
            entity_refs=entity_refs,
            event_refs=event_refs,
            location_refs=location_refs,
            faction_refs=faction_refs,
            node_id=node_id,
        )
        log_runtime(
            "event_retrieval",
            usable_for=usable_for,
            layer=layer,
            hierarchy_layers=hierarchy_layers,
            query=(query or "")[:120],
            node_id=node_id,
            preferred_chunk_ids=preferred_chunk_ids,
            returned_chunk_ids=[chunk.chunk_id for chunk in chunks],
            event_refs=event_refs,
            entity_refs=entity_refs,
            location_refs=location_refs,
        )
        return {
            "chunks": chunks,
            "contexts": [self._format_chunk(chunk) for chunk in chunks],
            "preferred_chunk_ids": preferred_chunk_ids,
            "hierarchy_layers": hierarchy_layers,
        }
