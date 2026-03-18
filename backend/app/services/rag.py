from __future__ import annotations

import math
import re
from collections import Counter
from typing import Iterable, List, Tuple

from app.models.schemas import NovelKnowledge, RagChunk

TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_\u4e00-\u9fff]+")


class SimpleRAG:
    """Layered lexical retriever over structured knowledge chunks plus source excerpts."""

    def __init__(self, knowledge: NovelKnowledge) -> None:
        self.knowledge = knowledge
        self.chunks: List[RagChunk] = knowledge.rag_chunks or [
            RagChunk(
                chunk_id="fallback-1",
                text=knowledge.condensed.condensed_text or knowledge.world.story_overview or knowledge.world.setting,
                raw_excerpt=(knowledge.condensed.condensed_text or "")[:600],
                tags=["fallback"],
                source_type="narrative",
            )
        ]
        self.chunk_by_id = {chunk.chunk_id: chunk for chunk in self.chunks}
        self.chunk_vectors = {
            chunk.chunk_id: self._vectorize((chunk.text or "") + "\n" + (chunk.raw_excerpt or ""))
            for chunk in self.chunks
        }
        self.chunk_token_lengths = {
            chunk_id: sum(vector.values())
            for chunk_id, vector in self.chunk_vectors.items()
        }
        self.avg_chunk_length = (
            sum(self.chunk_token_lengths.values()) / max(1, len(self.chunk_token_lengths))
        )
        self.doc_freqs: Counter[str] = Counter()
        for vector in self.chunk_vectors.values():
            for token in vector.keys():
                self.doc_freqs[token] += 1
        self.alias_to_entity = {
            (key or "").strip().lower(): value
            for key, value in (knowledge.world_graph.alias_to_entity or {}).items()
        }
        self.layered = knowledge.layered_rag

    def _vectorize(self, text: str) -> Counter[str]:
        return Counter(token.lower() for token in TOKEN_PATTERN.findall(text))

    def _cosine(self, left: Counter[str], right: Counter[str]) -> float:
        if not left or not right:
            return 0.0
        common = set(left.keys()) & set(right.keys())
        dot = sum(left[token] * right[token] for token in common)
        lnorm = math.sqrt(sum(value * value for value in left.values()))
        rnorm = math.sqrt(sum(value * value for value in right.values()))
        if lnorm == 0 or rnorm == 0:
            return 0.0
        return dot / (lnorm * rnorm)

    def _idf(self, token: str) -> float:
        doc_count = max(1, len(self.chunk_vectors))
        freq = self.doc_freqs.get(token, 0)
        return math.log(1 + (doc_count - freq + 0.5) / (freq + 0.5))

    def _bm25_score(self, query_vec: Counter[str], chunk_id: str, *, k1: float = 1.5, b: float = 0.75) -> float:
        if not query_vec:
            return 0.0
        chunk_vec = self.chunk_vectors.get(chunk_id)
        if not chunk_vec:
            return 0.0
        doc_len = max(1, self.chunk_token_lengths.get(chunk_id, 0))
        avg_len = max(1.0, self.avg_chunk_length)
        score = 0.0
        for token, qtf in query_vec.items():
            tf = chunk_vec.get(token, 0)
            if tf <= 0:
                continue
            denom = tf + k1 * (1 - b + b * doc_len / avg_len)
            score += self._idf(token) * ((tf * (k1 + 1)) / max(1e-9, denom)) * (1 + math.log1p(qtf))
        return score

    def _normalize_entity(self, name: str) -> str:
        clean = (name or "").strip().lower()
        if not clean:
            return ""
        return self.alias_to_entity.get(clean, clean)

    def _normalize_tokens(self, values: Iterable[str] | None) -> set[str]:
        normalized: set[str] = set()
        for value in values or []:
            token = self._normalize_entity(str(value or ""))
            if token:
                normalized.add(token)
        return normalized

    def _exact_match_boost(
        self,
        query: str,
        query_vec: Counter[str],
        chunk: RagChunk,
        *,
        entity_refs: Iterable[str] | None = None,
        event_refs: Iterable[str] | None = None,
        location_refs: Iterable[str] | None = None,
        faction_refs: Iterable[str] | None = None,
    ) -> float:
        query_text = (query or "").strip().lower()
        chunk_text = "\n".join([chunk.text or "", chunk.raw_excerpt or ""]).lower()
        boost = 0.0
        if query_text and len(query_text) >= 2 and query_text in chunk_text:
            boost += 0.9

        chunk_tokens = self.chunk_vectors.get(chunk.chunk_id, Counter())
        query_terms = list(query_vec.keys())
        if query_terms:
            matched_terms = sum(1 for token in query_terms if chunk_tokens.get(token, 0) > 0)
            coverage = matched_terms / max(1, len(query_terms))
            boost += coverage * 0.45

        chunk_entities = self._normalize_tokens(chunk.character_refs)
        chunk_events = self._normalize_tokens(chunk.event_refs)
        chunk_locations = self._normalize_tokens(chunk.location_refs)
        chunk_factions = self._normalize_tokens(chunk.faction_refs)

        wanted_entities = self._normalize_tokens(entity_refs)
        wanted_events = self._normalize_tokens(event_refs)
        wanted_locations = self._normalize_tokens(location_refs)
        wanted_factions = self._normalize_tokens(faction_refs)

        if wanted_entities.intersection(chunk_entities):
            boost += 0.55
        if wanted_events.intersection(chunk_events):
            boost += 0.5
        if wanted_locations.intersection(chunk_locations):
            boost += 0.35
        if wanted_factions.intersection(chunk_factions):
            boost += 0.35

        if chunk.chapter_range:
            chapter_text = chunk.chapter_range.lower()
            if any(token in chapter_text for token in query_terms[:4]):
                boost += 0.12
        return boost

    def _second_pass_rerank(
        self,
        query: str,
        query_vec: Counter[str],
        first_pass: List[Tuple[float, RagChunk]],
        *,
        preferred_chunk_ids: Iterable[str] | None = None,
        usable_for: str | None = None,
        entity_refs: Iterable[str] | None = None,
        event_refs: Iterable[str] | None = None,
        location_refs: Iterable[str] | None = None,
        faction_refs: Iterable[str] | None = None,
    ) -> List[Tuple[float, RagChunk]]:
        preferred_set = set(preferred_chunk_ids or [])
        reranked: List[Tuple[float, RagChunk]] = []
        for first_score, chunk in first_pass:
            rerank_score = first_score
            rerank_score += self._cosine(query_vec, self.chunk_vectors.get(chunk.chunk_id, Counter())) * 0.35
            rerank_score += self._exact_match_boost(
                query,
                query_vec,
                chunk,
                entity_refs=entity_refs,
                event_refs=event_refs,
                location_refs=location_refs,
                faction_refs=faction_refs,
            )
            if chunk.chunk_id in preferred_set:
                rerank_score += 0.2
            if usable_for and chunk.usable_for and usable_for in chunk.usable_for:
                rerank_score += 0.08
            reranked.append((rerank_score, chunk))
        reranked.sort(key=lambda item: item[0], reverse=True)
        return reranked

    def _add_ids(self, target: set[str], values: Iterable[str] | None) -> None:
        if not values:
            return
        for item in values:
            if item:
                target.add(item)

    def _candidate_ids_for(
        self,
        *,
        layer: str | None = None,
        hierarchy_layers: Iterable[str] | None = None,
        preferred_chunk_ids: Iterable[str] | None = None,
        usable_for: str | None = None,
        entity_refs: Iterable[str] | None = None,
        event_refs: Iterable[str] | None = None,
        location_refs: Iterable[str] | None = None,
        faction_refs: Iterable[str] | None = None,
        node_id: str | None = None,
    ) -> set[str]:
        candidate_ids: set[str] = set()
        fallback_ids: set[str] = set()
        self._add_ids(candidate_ids, preferred_chunk_ids)
        self._add_ids(fallback_ids, preferred_chunk_ids)
        if layer:
            layer_ids = self.layered.layers.get(layer, [])
            self._add_ids(candidate_ids, layer_ids)
            self._add_ids(fallback_ids, layer_ids)
        if node_id:
            node_ids = self.layered.node_to_chunks.get(node_id, [])
            self._add_ids(candidate_ids, node_ids)
            self._add_ids(fallback_ids, node_ids)
        for item in event_refs or []:
            event_ids = self.layered.event_chunks.get(item, [])
            self._add_ids(candidate_ids, event_ids)
            self._add_ids(fallback_ids, event_ids)
        for item in entity_refs or []:
            normalized = self._normalize_entity(item)
            entity_ids = self.layered.entity_chunks.get(normalized, [])
            self._add_ids(candidate_ids, entity_ids)
            self._add_ids(fallback_ids, entity_ids)
        for item in location_refs or []:
            location_ids = self.layered.location_chunks.get(item, [])
            self._add_ids(candidate_ids, location_ids)
            self._add_ids(fallback_ids, location_ids)
        for item in faction_refs or []:
            faction_ids = self.layered.faction_chunks.get(item, [])
            self._add_ids(candidate_ids, faction_ids)
            self._add_ids(fallback_ids, faction_ids)
        if usable_for:
            filtered = {
                chunk_id
                for chunk_id in candidate_ids
                if chunk_id in self.chunk_by_id and (
                    not self.chunk_by_id[chunk_id].usable_for or usable_for in self.chunk_by_id[chunk_id].usable_for
                )
            }
            if filtered:
                candidate_ids = filtered
            else:
                safe_ids = {
                    chunk_id
                    for chunk_id in fallback_ids
                    if chunk_id in self.chunk_by_id and (
                        not self.chunk_by_id[chunk_id].usable_for or usable_for in self.chunk_by_id[chunk_id].usable_for
                    )
                }
                if safe_ids:
                    candidate_ids = safe_ids
        hierarchy_set = {item for item in (hierarchy_layers or []) if item}
        if hierarchy_set:
            expanded_ids = set(candidate_ids)
            for chunk_id in list(candidate_ids):
                layers_for_chunk = set(self.layered.chunk_layers.get(chunk_id, []))
                if "chunk" in hierarchy_set:
                    expanded_ids.add(chunk_id)
                if "batch" in hierarchy_set:
                    for batch_id, raw_chunk_ids in self.layered.batch_to_chunks.items():
                        if chunk_id in raw_chunk_ids:
                            self._add_ids(expanded_ids, self.layered.batch_chunks.get(batch_id, []))
                if "stage" in hierarchy_set:
                    for stage_name, batch_ids in self.layered.stage_to_batches.items():
                        related_raw = {
                            raw_id
                            for batch_id in batch_ids
                            for raw_id in self.layered.batch_to_chunks.get(batch_id, [])
                        }
                        if chunk_id in related_raw or stage_name in layers_for_chunk:
                            self._add_ids(expanded_ids, self.layered.stage_chunks.get(stage_name, []))
            candidate_ids = {
                chunk_id
                for chunk_id in expanded_ids
                if not hierarchy_set or hierarchy_set.intersection(self.layered.chunk_layers.get(chunk_id, []))
            } or expanded_ids
        if not candidate_ids:
            candidate_ids = set(fallback_ids)
        if not candidate_ids:
            layer_safe_ids: set[str] = set()
            for key in (layer, "event", "character", "world", "original"):
                if key:
                    self._add_ids(layer_safe_ids, self.layered.layers.get(key, []))
            candidate_ids = layer_safe_ids
        if not candidate_ids:
            candidate_ids = set(self.chunk_by_id.keys())
        return candidate_ids

    def retrieve_chunks(
        self,
        query: str,
        top_k: int = 3,
        *,
        layer: str | None = None,
        hierarchy_layers: Iterable[str] | None = None,
        preferred_chunk_ids: Iterable[str] | None = None,
        usable_for: str | None = None,
        entity_refs: Iterable[str] | None = None,
        event_refs: Iterable[str] | None = None,
        location_refs: Iterable[str] | None = None,
        faction_refs: Iterable[str] | None = None,
        node_id: str | None = None,
    ) -> List[RagChunk]:
        qvec = self._vectorize(query)
        candidate_ids = self._candidate_ids_for(
            layer=layer,
            hierarchy_layers=hierarchy_layers,
            preferred_chunk_ids=preferred_chunk_ids,
            usable_for=usable_for,
            entity_refs=entity_refs,
            event_refs=event_refs,
            location_refs=location_refs,
            faction_refs=faction_refs,
            node_id=node_id,
        )
        scored: List[Tuple[float, RagChunk]] = []
        preferred_set = set(preferred_chunk_ids or [])
        retrieval_pool = max(top_k * 4, 12)
        for chunk_id in candidate_ids:
            chunk = self.chunk_by_id.get(chunk_id)
            if not chunk:
                continue
            score = self._bm25_score(qvec, chunk_id)
            if chunk_id in preferred_set:
                score += 0.35
            if layer and chunk_id in self.layered.layers.get(layer, []):
                score += 0.2
            if hierarchy_layers and set(hierarchy_layers).intersection(self.layered.chunk_layers.get(chunk_id, [])):
                score += 0.18
            if usable_for and chunk.usable_for and usable_for in chunk.usable_for:
                score += 0.15
            score += min(0.2, max(0, chunk.style_weight) * 0.02)
            if score > 0:
                scored.append((score, chunk))
        scored.sort(key=lambda item: item[0], reverse=True)
        reranked = self._second_pass_rerank(
            query,
            qvec,
            scored[:retrieval_pool],
            preferred_chunk_ids=preferred_chunk_ids,
            usable_for=usable_for,
            entity_refs=entity_refs,
            event_refs=event_refs,
            location_refs=location_refs,
            faction_refs=faction_refs,
        )
        return [chunk for score, chunk in reranked[:top_k] if score > 0]

    def retrieve(
        self,
        query: str,
        top_k: int = 3,
        *,
        layer: str | None = None,
        hierarchy_layers: Iterable[str] | None = None,
        preferred_chunk_ids: Iterable[str] | None = None,
        usable_for: str | None = None,
        entity_refs: Iterable[str] | None = None,
        event_refs: Iterable[str] | None = None,
        location_refs: Iterable[str] | None = None,
        faction_refs: Iterable[str] | None = None,
        node_id: str | None = None,
    ) -> List[str]:
        results: List[str] = []
        for chunk in self.retrieve_chunks(
            query,
            top_k=top_k,
            layer=layer,
            hierarchy_layers=hierarchy_layers,
            preferred_chunk_ids=preferred_chunk_ids,
            usable_for=usable_for,
            entity_refs=entity_refs,
            event_refs=event_refs,
            location_refs=location_refs,
            faction_refs=faction_refs,
            node_id=node_id,
        ):
            refs: List[str] = []
            if chunk.character_refs:
                refs.append("人物:" + "、".join(chunk.character_refs[:3]))
            if chunk.location_refs:
                refs.append("地点:" + "、".join(chunk.location_refs[:2]))
            if chunk.event_refs:
                refs.append("事件:" + "、".join(chunk.event_refs[:2]))
            if chunk.chapter_range:
                refs.append("章节:" + chunk.chapter_range)
            if chunk.source_start_offset or chunk.source_end_offset:
                refs.append(f"原文:{chunk.source_start_offset}-{chunk.source_end_offset}")
            if layer:
                refs.append("层级:" + layer)
            header = f"[{' ; '.join(refs)}]\n" if refs else ""
            body = "结构摘要: " + (chunk.text or "")
            if chunk.raw_excerpt:
                body += "\n原文片段: " + chunk.raw_excerpt
            results.append(header + body)
        return results
