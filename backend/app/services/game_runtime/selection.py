from __future__ import annotations

import random
from typing import Any, Dict, List

from app.models.schemas import EventSourceBlock, EventTemplate, EventWindow, NovelKnowledge
from app.runtime_logs import log_runtime
from app.services.npc_agent import npc_agent
from app.services.rag import RagChunk, SimpleRAG
from app.services.skills import runtime_skill_hub

from .common import clean_game_text, dedupe


class SelectionMixin:
    def _chunk_summary_lookup(self, knowledge: NovelKnowledge) -> Dict[str, Any]:
        return {item.chunk_id: item for item in knowledge.condensed.chunk_summaries}

    def _detect_level_from_text(self, knowledge: NovelKnowledge, text: str) -> str:
        snippets = [text]
        probe_event = EventTemplate(
            event_id="text-inference",
            name="text-inference",
            summary=self._trim(clean_game_text(text), 120) or "基于当前上下文的临时境界推断。",
            stage="mid",
        )
        return runtime_skill_hub.power_system.judge_level(
            knowledge,
            probe_event,
            level_candidates=snippets,
            normalize_level=self._normalize_level,
            related_characters=[],
            realm_rank_lookup=self._realm_rank_lookup,
            is_lotm_world=self._is_lotm_world,
            lotm_default_level_for_stage=self._lotm_default_level_for_stage,
            canonical_stage=self._canonical_stage,
        )

    def _event_window_chunk_ids(self, knowledge: NovelKnowledge, event: EventTemplate, node_id: str = "") -> List[str]:
        ids = list(event.source_chunk_ids)
        if knowledge.layered_rag.event_window_chunks:
            for window in knowledge.event_windows:
                if window.event_id == event.event_id and (not node_id or window.node_id == node_id):
                    ids.extend(window.chunk_ids)
        return dedupe(ids)

    def _pick_equipment(self, knowledge: NovelKnowledge, level: str, event: EventTemplate) -> tuple[List[str], List[str]]:
        related = self._related_event_characters(knowledge, event)
        rag = self.rags.get(knowledge.novel_id) or SimpleRAG(knowledge)
        chunk_texts: List[str] = []
        for chunk_id in self._event_window_chunk_ids(knowledge, event):
            chunk = rag.chunk_by_id.get(chunk_id)
            if chunk:
                chunk_texts.append(chunk.raw_excerpt or chunk.text or "")
        db = self.knowledge_dbs.get(knowledge.novel_id)
        neighbor_names: List[str] = []
        if db is not None and db.exists():
            for name in event.involved_characters[:2]:
                neighbor_names.extend(db.graph_neighbors(name, limit=6).get("entities", []))
        context_terms = " ".join(
            [
                event.summary,
                event.trigger_context,
                " ".join(event.stakes),
                " ".join(event.related_locations),
                " ".join(chunk_texts[:4]),
                " ".join(neighbor_names[:6]),
                " ".join(card.detailed_background for card in related if card.detailed_background),
                " ".join(card.level for card in related if card.level),
                " ".join(card.canonical_power for card in related if card.canonical_power),
                " ".join(item for card in related for item in card.signature_items),
            ]
        )
        weapons, artifacts = runtime_skill_hub.power_system.pick_equipment(
            knowledge,
            normalized_level=self._normalize_level(knowledge, level),
            related_characters=related,
            context_hits=self._context_term_hits,
            context_text=context_terms,
            is_lotm_world=self._is_lotm_world,
        )
        if not weapons:
            weapons = list(knowledge.power_system.common_weapons[:2])
        if not artifacts:
            artifacts = list((knowledge.power_system.special_resources or knowledge.power_system.resource_types)[:2])
        return dedupe(weapons)[:2], dedupe(artifacts)[:2]

    def _extract_npc_cards(self, knowledge: NovelKnowledge, event: EventTemplate, context: Dict[str, Any]) -> List[Any]:
        lookup: Dict[str, Any] = {}
        for card in knowledge.characters:
            for key in [card.name, *card.aliases]:
                if key:
                    lookup.setdefault(key.strip().lower(), card)
        db = self.knowledge_dbs.get(knowledge.novel_id)
        names = list(context.get("active_npcs", [])) + list(event.spawn_npcs) + list(event.involved_characters)
        chunk_ids = self._event_window_chunk_ids(knowledge, event, node_id=context.get("node_id", ""))
        if db is not None and db.exists():
            window = db.event_window(event.event_id, node_id=context.get("node_id", ""), limit=10)
            names.extend(window.get("characters", []))
            for name in event.involved_characters[:2]:
                names.extend(db.graph_neighbors(name, limit=6).get("entities", []))
        rag = self.rags.get(knowledge.novel_id) or SimpleRAG(knowledge)
        chunk_text = " ".join(
            (rag.chunk_by_id.get(chunk_id).raw_excerpt or rag.chunk_by_id.get(chunk_id).text or "")
            for chunk_id in chunk_ids
            if rag.chunk_by_id.get(chunk_id)
        )
        cards: List[Any] = []
        for name in dedupe(names):
            card = lookup.get(name.strip().lower())
            if not card:
                continue
            updates: Dict[str, Any] = {}
            if not card.detailed_background:
                updates["detailed_background"] = self._trim(chunk_text, 160)
            if not card.level:
                inferred = self._detect_level_from_text(knowledge, chunk_text)
                if inferred:
                    updates["level"] = inferred
            if updates:
                card = card.model_copy(update=updates)
            cards.append(card)
        return cards[:8] if cards else knowledge.characters[:6]

    def _build_background_brief(self, knowledge: NovelKnowledge, event: EventTemplate, context: Dict[str, Any]) -> str:
        parts = [
            f"世界：《{knowledge.title}》。",
            f"当前事件：{event.name}。",
            event.summary or event.trigger_context,
            context.get("prelude_summary", ""),
            f"地点：{event.related_locations[0]}。" if event.related_locations else "",
        ]
        return self._trim(" ".join(clean_game_text(part) for part in parts if clean_game_text(part)), 320)

    def _chunk_order_map(self, knowledge: NovelKnowledge) -> Dict[str, int]:
        return {item.chunk_id: int(getattr(item, "order", 0) or 0) for item in knowledge.condensed.chunk_summaries}

    def _expand_local_chunk_window(self, knowledge: NovelKnowledge, anchor_chunk_ids: List[str], radius: int = 2) -> List[str]:
        order_map = self._chunk_order_map(knowledge)
        if not order_map:
            return dedupe(anchor_chunk_ids)
        wanted_orders = set()
        for chunk_id in anchor_chunk_ids:
            order = order_map.get(chunk_id)
            if order is None:
                continue
            for offset in range(-radius, radius + 1):
                wanted_orders.add(order + offset)
        return [chunk_id for chunk_id, order in order_map.items() if order in wanted_orders]

    def _chunk_char_size(self, knowledge: NovelKnowledge, chunk_id: str) -> int:
        rag = self.rags.get(knowledge.novel_id) or SimpleRAG(knowledge)
        chunk = rag.chunk_by_id.get(chunk_id)
        if not chunk:
            return 0
        return len((chunk.raw_excerpt or chunk.text or "").strip())

    def _expand_chunk_window_with_budget(
        self,
        knowledge: NovelKnowledge,
        anchor_chunk_ids: List[str],
        *,
        min_chars: int,
        max_chunks: int,
        radius: int,
    ) -> List[str]:
        expanded = self._expand_local_chunk_window(knowledge, anchor_chunk_ids, radius=radius)
        order_map = self._chunk_order_map(knowledge)
        ordered = sorted(dedupe(expanded or anchor_chunk_ids), key=lambda item: order_map.get(item, 10**9))
        selected: List[str] = []
        total_chars = 0
        for chunk_id in ordered:
            selected.append(chunk_id)
            total_chars += self._chunk_char_size(knowledge, chunk_id)
            if len(selected) >= max_chunks or total_chars >= min_chars:
                break
        return selected or dedupe(anchor_chunk_ids)

    def _window_objective_text(self, window: EventWindow, event: EventTemplate) -> str:
        return " ".join(
            part
            for part in [
                event.objective_type,
                event.objective_target,
                event.immediate_goal,
                window.summary,
                window.prelude_summary,
                window.consequence_summary,
                " ".join(window.key_conflicts[:4]),
            ]
            if str(part or "").strip()
        )

    def _window_score(self, knowledge: NovelKnowledge, window: EventWindow, event: EventTemplate) -> int:
        score = max(1, int(window.importance_score or event.importance_score or 1))
        score += min(18, len(window.chunk_ids) * 2)
        score += min(12, len(window.characters) * 3)
        score += min(8, len(window.key_conflicts) * 2)
        objective_text = self._window_objective_text(window, event)
        if "杀" in objective_text or "护" in objective_text or "夺" in objective_text:
            score += 12
        if window.prelude_summary:
            score += 4
        if window.consequence_summary:
            score += 4
        return score

    def _stage_diverse_window_shortlist(
        self,
        ranked_windows: List[EventWindow],
        event_lookup: Dict[str, EventTemplate],
        *,
        per_stage: int,
        overall_limit: int,
    ) -> List[EventWindow]:
        buckets: Dict[str, List[EventWindow]] = {"early": [], "mid": [], "late": [], "other": []}
        for window in ranked_windows:
            event = event_lookup.get(window.event_id)
            stage = str((window.story_stage or getattr(event, "stage", "") or "")).strip().lower()
            if stage not in buckets:
                stage = "other"
            buckets[stage].append(window)
        shortlist: List[EventWindow] = []
        for stage in ("early", "mid", "late", "other"):
            shortlist.extend(buckets[stage][:per_stage])
        if len(shortlist) < overall_limit:
            seen = {item.window_id for item in shortlist}
            for window in ranked_windows:
                if window.window_id in seen:
                    continue
                shortlist.append(window)
                seen.add(window.window_id)
                if len(shortlist) >= overall_limit:
                    break
        return shortlist[:overall_limit]

    def _context_from_event_window(self, window: EventWindow, event: EventTemplate, knowledge: NovelKnowledge) -> Dict[str, Any]:
        recommended = dedupe(window.recommended_actions or event.suggested_opening_actions)[:4]
        return {
            "stage": window.story_stage or event.stage,
            "chapter_range": window.chapter_range or event.chapter_range,
            "anchor_chunk_ids": list(window.chunk_ids[:3]),
            "source_chunk_ids": list(window.chunk_ids),
            "selection_mode": "event_window",
            "node_id": window.node_id,
            "node_title": window.title or event.name,
            "recommended_actions": recommended,
            "public_channel_context": list(window.public_channel_seed),
            "player_objective": event.immediate_goal,
            "survival_goal": event.survival_goal,
            "scene_brief": self._trim(window.summary or event.entry_scene or event.summary, 220),
            "prelude_summary": self._trim(window.prelude_summary or event.trigger_context, 180),
            "consequence_summary": self._trim(window.consequence_summary or event.survival_goal, 180),
            "active_npcs": dedupe(list(window.characters) + list(event.spawn_npcs) + list(event.involved_characters))[:5],
            "mission_deadline": event.time_pressure,
            "window_id": window.window_id,
            "summary": window.summary,
        }

    def _select_event_and_context_windows_weighted(self, knowledge: NovelKnowledge) -> tuple[EventTemplate, Dict[str, Any]]:
        event_lookup = {item.event_id: item for item in knowledge.event_templates}
        windows = [item for item in knowledge.event_windows if item.chunk_ids and item.event_id in event_lookup]
        if not windows:
            return self._fallback_event_and_context(knowledge)
        ranked = sorted(
            windows,
            key=lambda item: self._window_score(knowledge, item, event_lookup[item.event_id]),
            reverse=True,
        )
        shortlist = self._stage_diverse_window_shortlist(
            ranked,
            event_lookup,
            per_stage=4,
            overall_limit=min(18, len(ranked)),
        )
        weights = []
        for item in shortlist:
            event = event_lookup[item.event_id]
            base_score = self._window_score(knowledge, item, event)
            stage = str((item.story_stage or event.stage or "")).strip().lower()
            stage_bonus = {"early": 1.0, "mid": 1.05, "late": 1.12}.get(stage, 1.0)
            weights.append(max(1.0, base_score * stage_bonus))
        selected = random.choices(shortlist, weights=weights, k=1)[0]
        event = event_lookup[selected.event_id]
        log_runtime(
            "event_window_selected",
            novel_id=knowledge.novel_id,
            event_id=event.event_id,
            event_name=event.name,
            window_id=selected.window_id,
            score=self._window_score(knowledge, selected, event),
            chunk_ids=selected.chunk_ids,
        )
        return event, self._context_from_event_window(selected, event, knowledge)

    def _event_source_blocks(self, knowledge: NovelKnowledge, event: EventTemplate, context: Dict[str, Any]) -> List[EventSourceBlock]:
        rag = self.rags.get(knowledge.novel_id) or SimpleRAG(knowledge)
        anchor_ids = dedupe(list(context.get("anchor_chunk_ids", [])) + list(context.get("source_chunk_ids", [])) + list(event.source_chunk_ids))
        if not anchor_ids:
            return []
        chunk_order = self._chunk_order_map(knowledge)
        ordered_anchor_ids = sorted(dedupe(anchor_ids), key=lambda item: chunk_order.get(item, 10**9))
        if len(ordered_anchor_ids) > 6:
            slices = [ordered_anchor_ids[: len(ordered_anchor_ids) // 3 or 1]]
            middle_start = len(ordered_anchor_ids) // 3
            middle_end = max(middle_start + 1, (len(ordered_anchor_ids) * 2) // 3)
            slices.append(ordered_anchor_ids[middle_start:middle_end])
            slices.append(ordered_anchor_ids[middle_end:])
            sampled_anchor_ids: List[str] = []
            for group in slices:
                pool = [item for item in group if item]
                if pool:
                    sampled_anchor_ids.append(random.choice(pool))
            if random.random() < 0.45:
                extras = [item for item in ordered_anchor_ids if item not in sampled_anchor_ids]
                if extras:
                    sampled_anchor_ids.append(random.choice(extras))
        else:
            sampled_anchor_ids = ordered_anchor_ids
        primary_ids = self._expand_chunk_window_with_budget(
            knowledge,
            sampled_anchor_ids or ordered_anchor_ids,
            min_chars=3200,
            max_chunks=8,
            radius=3,
        )
        wider_ids = self._expand_chunk_window_with_budget(
            knowledge,
            ordered_anchor_ids,
            min_chars=5600,
            max_chunks=14,
            radius=6,
        )
        selected_ids = list(primary_ids)
        remaining_ids = [
            chunk_id
            for chunk_id in sorted(dedupe(wider_ids), key=lambda item: chunk_order.get(item, 10**9))
            if chunk_id not in selected_ids
        ]
        if remaining_ids:
            anchor_orders = [chunk_order.get(item, 10**9) for item in sampled_anchor_ids or ordered_anchor_ids]
            weighted_candidates: List[tuple[float, str]] = []
            for chunk_id in remaining_ids:
                order = chunk_order.get(chunk_id, 10**9)
                distance = min((abs(order - anchor_order) for anchor_order in anchor_orders), default=0)
                weight = 1.0 + min(6.0, distance / 8.0)
                if random.random() < 0.18:
                    weight *= 1.35
                weighted_candidates.append((weight, chunk_id))
            extra_count = 1 if len(primary_ids) >= 4 else 2
            extra_count = min(extra_count, len(weighted_candidates))
            if extra_count > 0:
                picks = random.choices(
                    [item[1] for item in weighted_candidates],
                    weights=[item[0] for item in weighted_candidates],
                    k=extra_count,
                )
                for chunk_id in picks:
                    if chunk_id not in selected_ids:
                        selected_ids.append(chunk_id)
        ordered_ids = sorted(dedupe(selected_ids or wider_ids or ordered_anchor_ids), key=lambda item: chunk_order.get(item, 10**9))
        blocks: List[EventSourceBlock] = []
        total_chars = 0
        for chunk_id in ordered_ids:
            chunk = rag.chunk_by_id.get(chunk_id)
            if not chunk:
                continue
            excerpt = (chunk.raw_excerpt or chunk.text or "").strip()
            if not excerpt:
                continue
            trimmed = self._trim(excerpt, 1200)
            if not trimmed:
                continue
            blocks.append(EventSourceBlock(chunk_id=chunk.chunk_id, chapter_range=chunk.chapter_range, excerpt=trimmed))
            total_chars += len(trimmed)
            if total_chars >= 2800 and len(blocks) >= 3:
                break
        log_runtime(
            "event_source_window",
            novel_id=knowledge.novel_id,
            event_id=event.event_id,
            event_name=event.name,
            anchor_chunk_ids=anchor_ids,
            selected_chunk_ids=[block.chunk_id for block in blocks],
            total_chars=total_chars,
        )
        return blocks

    def _fallback_event_and_context(self, knowledge: NovelKnowledge) -> tuple[EventTemplate, Dict[str, Any]]:
        rag = self.rags.get(knowledge.novel_id) or SimpleRAG(knowledge)
        summary_lookup = self._chunk_summary_lookup(knowledge)
        candidates: List[tuple[RagChunk, Any, int]] = []
        for chunk in knowledge.rag_chunks:
            summary = summary_lookup.get(chunk.chunk_id)
            score = 1
            score += min(18, len(chunk.event_refs) * 8)
            score += min(12, len(chunk.character_refs) * 3)
            score += min(8, len(chunk.location_refs) * 2)
            if summary:
                score += min(14, len(summary.key_events) * 5)
                score += min(10, len(summary.active_characters) * 2)
            if chunk.raw_excerpt:
                score += 12
            if score > 8:
                candidates.append((chunk, summary, score))
        if not candidates:
            chunk = next((item for item in knowledge.rag_chunks if item.text or item.raw_excerpt), None)
            if chunk is None:
                raise ValueError("no playable event found")
            event = EventTemplate(
                event_id=f"{knowledge.novel_id}-fallback-{chunk.chunk_id}",
                name="关键事件",
                stage="mid",
                summary=self._trim(chunk.raw_excerpt or chunk.text or "", 320),
                related_locations=list(chunk.location_refs[:3]),
                involved_characters=list(chunk.character_refs[:6]),
                source_chunk_ids=[chunk.chunk_id],
            )
            return event, {
                "stage": "mid",
                "chapter_range": chunk.chapter_range,
                "anchor_chunk_ids": [chunk.chunk_id],
                "source_chunk_ids": [chunk.chunk_id],
                "active_npcs": list(chunk.character_refs[:4]),
                "scene_brief": self._trim(chunk.raw_excerpt or chunk.text or "", 220),
                "window_id": "",
            }
        candidates.sort(key=lambda item: item[2], reverse=True)
        shortlist = candidates[: min(18, len(candidates))]
        anchor_chunk, _, _ = random.choices(shortlist, weights=[item[2] for item in shortlist], k=1)[0]
        source_chunk_ids = self._expand_chunk_window_with_budget(
            knowledge,
            [anchor_chunk.chunk_id],
            min_chars=5200,
            max_chunks=12,
            radius=6,
        )
        summaries = [summary_lookup.get(chunk_id) for chunk_id in source_chunk_ids if summary_lookup.get(chunk_id)]
        active_characters = dedupe(
            [name for summary in summaries for name in getattr(summary, "active_characters", [])]
            + [name for chunk_id in source_chunk_ids for name in getattr(rag.chunk_by_id.get(chunk_id), "character_refs", [])]
        )
        related_locations = dedupe(
            [name for summary in summaries for name in getattr(summary, "present_locations", [])]
            + [name for chunk_id in source_chunk_ids for name in getattr(rag.chunk_by_id.get(chunk_id), "location_refs", [])]
        )
        key_events = dedupe(
            [name for summary in summaries for name in getattr(summary, "key_events", [])]
            + [name for chunk_id in source_chunk_ids for name in getattr(rag.chunk_by_id.get(chunk_id), "event_refs", [])]
        )
        event_name = next((item for item in key_events if item and item not in {"关键事件", "事件"}), "") or "关键事件"
        summary_text = " ".join(
            self._trim(getattr(summary, "summary", ""), 120)
            for summary in summaries
            if getattr(summary, "summary", "")
        )
        objective_target = related_locations[0] if related_locations else (active_characters[0] if active_characters else event_name)
        chapter_range = next((getattr(summary, "chapter_range", "") for summary in summaries if getattr(summary, "chapter_range", "")), "")
        event = EventTemplate(
            event_id=f"{knowledge.novel_id}-fallback-window-{source_chunk_ids[0]}",
            name=event_name,
            stage="mid",
            summary=self._trim(summary_text, 320),
            event_type="merged_chunk_window",
            objective_type="investigate_truth",
            objective_target=objective_target,
            time_pressure="事件正在迅速推进",
            chapter_range=chapter_range,
            involved_characters=active_characters[:8],
            related_locations=related_locations[:4],
            entry_scene=self._trim(summary_text, 220),
            survival_goal="在不暴露真实来历的前提下活过当前关键阶段。",
            success_conditions=[self._trim(key_events[0], 40)] if key_events else [],
            spawn_npcs=active_characters[:4],
            source_chunk_ids=source_chunk_ids,
            importance_score=65,
        )
        context = {
            "stage": "mid",
            "chapter_range": chapter_range,
            "anchor_chunk_ids": [anchor_chunk.chunk_id],
            "source_chunk_ids": source_chunk_ids,
            "selection_mode": "merged_fallback_window",
            "node_id": "",
            "node_title": event.name,
            "recommended_actions": [],
            "public_channel_context": [],
            "player_objective": "",
            "survival_goal": event.survival_goal,
            "scene_brief": self._trim(summary_text, 220),
            "prelude_summary": self._trim(" ".join(getattr(summary, "story_progress", "") for summary in summaries[:2]), 180),
            "consequence_summary": self._trim(" ".join(getattr(summary, "story_progress", "") for summary in summaries[-2:]), 180),
            "active_npcs": active_characters[:4],
            "mission_deadline": event.time_pressure,
            "window_id": f"{knowledge.novel_id}-fallback-window",
        }
        return event, context

    def _history_node_lookup(self, knowledge: NovelKnowledge, event_id: str):
        for node in knowledge.event_history_graph.nodes:
            if node.event_id == event_id:
                return node
        return None

    def _history_context(self, knowledge: NovelKnowledge, event: EventTemplate) -> Dict[str, Any]:
        node = self._history_node_lookup(knowledge, event.event_id)
        if not node:
            return {}
        lookup = {item.event_id: item for item in knowledge.event_history_graph.nodes}
        prev_titles = [(lookup.get(event_id).title or lookup.get(event_id).summary) for event_id in node.previous_event_ids[:2] if lookup.get(event_id)]
        next_titles = [(lookup.get(event_id).title or lookup.get(event_id).summary) for event_id in node.next_event_ids[:3] if lookup.get(event_id)]
        return {
            "history_node_id": node.history_id,
            "history_prelude": node.prelude_summary,
            "history_summary": node.summary,
            "history_consequence": node.consequence_summary,
            "history_previous": prev_titles,
            "history_next": next_titles,
            "history_entry_weight": node.entry_weight,
        }

    def _history_branch_targets(self, knowledge: NovelKnowledge, event_id: str, outcome_tag: str) -> List[str]:
        node = self._history_node_lookup(knowledge, event_id)
        if not node:
            return []
        normalized = (outcome_tag or "neutral").strip().lower()
        if normalized == "good":
            targets = node.good_event_ids
        elif normalized == "bad":
            targets = node.bad_event_ids
        else:
            targets = node.neutral_event_ids or node.next_event_ids
        return [item for item in targets if item]

    def _best_window_for_event(self, knowledge: NovelKnowledge, event_id: str) -> EventWindow | None:
        event_lookup = {item.event_id: item for item in knowledge.event_templates}
        event = event_lookup.get(event_id)
        if not event:
            return None
        windows = [item for item in knowledge.event_windows if item.event_id == event_id]
        if not windows:
            return None
        windows.sort(key=lambda item: self._window_score(knowledge, item, event), reverse=True)
        return windows[0]

    async def _advance_session_via_history_graph(self, session, knowledge: NovelKnowledge, *, outcome_tag: str) -> bool:
        current_event = self._current_event(session, knowledge)
        targets = self._history_branch_targets(knowledge, current_event.event_id, outcome_tag)
        if not targets:
            return False
        event_lookup = {item.event_id: item for item in knowledge.event_templates}
        for target_event_id in targets:
            next_event = event_lookup.get(target_event_id)
            if not next_event:
                continue
            window = self._best_window_for_event(knowledge, target_event_id)
            if not window:
                continue
            context = self._context_from_event_window(window, next_event, knowledge)
            context.update(self._history_context(knowledge, next_event))
            session.current_event_id = next_event.event_id
            session.current_event_name = next_event.name
            session.current_event_stage = context.get("stage") or next_event.stage
            session.current_event_summary = next_event.summary
            session.current_location = (next_event.related_locations[0] if next_event.related_locations else "")
            session.current_node_id = context.get("node_id", "")
            session.current_window_id = context.get("window_id", "")
            session.current_history_event_id = next_event.event_id
            session.current_chapter_range = context.get("chapter_range", "")
            session.current_story_stage = context.get("stage") or next_event.stage
            session.event_source_title = f"{knowledge.title} / {next_event.name}"
            session.event_source_blocks = self._event_source_blocks(knowledge, next_event, context)
            mission_main, side_tasks, hidden_goal = await self._generate_mission_bundle(knowledge, next_event, context)
            session.quests.main = mission_main
            session.quests.hidden = hidden_goal or next_event.survival_goal or session.quests.hidden
            session.mission_brief = mission_main
            session.side_tasks = side_tasks
            session.background_brief = self._build_background_brief(knowledge, next_event, context)
            session.suggested_actions = dedupe(list(context.get("recommended_actions", [])) + list(next_event.suggested_opening_actions))[:4]
            npc_cards = self._extract_npc_cards(knowledge, next_event, context)
            session.npc_profiles = await npc_agent.build_profiles(session, npc_cards, knowledge)
            session.active_npcs = dedupe([profile.name for profile in session.npc_profiles if profile.availability == "active"])
            npc_agent.initialize_memories(session)
            transition_text = f"局势推进到新事件《{next_event.name}》。新的主目标：{mission_main}"
            session.story_updates.append(transition_text)
            session.story_summaries.append(self._trim(transition_text, 140))
            session.npc_results.append(f"事件推进：{self._trim(next_event.summary or next_event.name, 56)}")
            self._persist_session(session)
            return True
        return False

    def _select_event_and_context(self, knowledge: NovelKnowledge) -> tuple[EventTemplate, Dict[str, Any]]:
        if not knowledge.event_history_graph.nodes:
            return self._select_event_and_context_windows_weighted(knowledge)
        event_lookup = {item.event_id: item for item in knowledge.event_templates}
        window_lookup: Dict[str, List[EventWindow]] = {}
        for window in knowledge.event_windows:
            window_lookup.setdefault(window.event_id, []).append(window)
        candidates: List[tuple[Any, EventWindow, EventTemplate, int]] = []
        entry_ids = set(knowledge.event_history_graph.entry_event_ids)
        for node in knowledge.event_history_graph.nodes:
            event = event_lookup.get(node.event_id)
            if not event:
                continue
            windows = window_lookup.get(node.event_id, [])
            if not windows:
                continue
            primary = sorted(windows, key=lambda item: self._window_score(knowledge, item, event), reverse=True)[0]
            score = self._window_score(knowledge, primary, event)
            score += max(0, int(node.importance_score or 0)) * 2
            score += max(0, int(node.entry_weight or 1)) * 3
            score += 18 if node.event_id in entry_ids else 0
            score += 8 if node.next_event_ids else 0
            candidates.append((node, primary, event, max(1, score)))
        if not candidates:
            return self._select_event_and_context_windows_weighted(knowledge)
        candidates.sort(key=lambda item: item[3], reverse=True)
        shortlist: List[tuple[Any, EventWindow, EventTemplate, int]] = []
        seen_stages: Dict[str, int] = {}
        for item in candidates:
            stage = str((item[1].story_stage or item[2].stage or "")).strip().lower() or "other"
            count = seen_stages.get(stage, 0)
            if count < 4 or len(shortlist) < 8:
                shortlist.append(item)
                seen_stages[stage] = count + 1
            if len(shortlist) >= min(14, len(candidates)):
                break
        weights = []
        for _, _, event, score in shortlist:
            stage = str((event.stage or "")).strip().lower()
            stage_bonus = {"early": 1.0, "mid": 1.04, "late": 1.1}.get(stage, 1.0)
            weights.append(max(1.0, score * stage_bonus))
        chosen_node, chosen_window, chosen_event, _ = random.choices(shortlist, weights=weights, k=1)[0]
        context = self._context_from_event_window(chosen_window, chosen_event, knowledge)
        context.update(self._history_context(knowledge, chosen_event))
        log_runtime(
            "history_graph_selected",
            novel_id=knowledge.novel_id,
            event_id=chosen_event.event_id,
            window_id=chosen_window.window_id,
            history_id=chosen_node.history_id,
        )
        return chosen_event, context

    def _retrieval_context(
        self,
        session,
        knowledge: NovelKnowledge,
        event: EventTemplate,
        *,
        query: str,
        usable_for: str,
        layer: str,
        npc_name: str = "",
    ) -> List[str]:
        rag = self.rags[knowledge.novel_id]
        entity_refs = [npc_name] if npc_name else list(event.involved_characters[:4])
        return runtime_skill_hub.event_retrieval.retrieve_context(
            knowledge,
            rag,
            query=query,
            top_k=4,
            preferred_chunk_ids=[block.chunk_id for block in session.event_source_blocks],
            usable_for=usable_for,
            layer=layer,
            entity_refs=entity_refs,
            event_refs=[event.event_id, event.name],
            location_refs=event.related_locations,
            node_id=session.current_node_id,
        )
