from __future__ import annotations

import asyncio
import json
import random
import re
import uuid
from typing import Any, AsyncIterator, Dict, List, Optional

from app.models.schemas import (
    ActionResponse,
    EventSourceBlock,
    EventTemplate,
    FixedModeOption,
    FixedModeTurn,
    GameStartRequest,
    GameStartResponse,
    GroupMessage,
    QuestState,
    SessionState,
)
from app.runtime_logs import log_runtime
from app.services.agent_runtime import agent_runtime
from app.services.llm_client import llm_client
from app.services.npc_agent import npc_agent

from .common import (
    clean_game_text,
    dedupe,
    ndjson,
    normalize_action_signature,
    normalize_run_mode,
    now,
    parse_json_object,
    sample_generation_params,
)


class GameplayMixin:
    FREE_MODE_SOFT_CLIMAX_TURN = 5
    FREE_MODE_IDEAL_END_TURN = 7
    FREE_MODE_DEADLINE_TURN = 10

    def _goal_type_from_text(self, text: str) -> str:
        source = (text or "").lower()
        if any(token in source for token in ["夺", "宝", "遗迹", "秘藏"]):
            return "seize_treasure"
        if any(token in source for token in ["杀", "斩", "刺杀", "消灭"]):
            return "kill_target"
        if any(token in source for token in ["护", "保护", "守住", "营救"]):
            return "protect_target"
        if any(token in source for token in ["活", "存活", "坚持", "撑到"]):
            return "survive_deadline"
        if any(token in source for token in ["阻止", "仪式", "献祭"]):
            return "stop_ritual"
        if any(token in source for token in ["谈判", "联盟", "说服"]):
            return "negotiate_alliance"
        return "investigate_truth"

    def _build_player_brief(self, player) -> str:
        parts = [f"姓名：{player.name}", f"身份：{player.identity}", clean_game_text(player.status_summary)]
        if player.level:
            parts.append(f"境界 / 序列：{player.level}")
        if player.weapons:
            parts.append("武器：" + " / ".join(player.weapons[:2]))
        if player.artifacts:
            parts.append("法宝 / 资源：" + " / ".join(player.artifacts[:2]))
        return " ".join(part for part in parts if part)

    def _build_power_brief(self, knowledge, player) -> str:
        system = knowledge.power_system
        pieces: List[str] = []
        if system.system_name:
            pieces.append(f"力量体系：{system.system_name}。")
        if player.level and player.level in system.realm_explanations:
            pieces.append(f"当前正式境界 / 序列：{player.level}。{system.realm_explanations[player.level]}")
        elif player.level:
            pieces.append(f"当前正式境界 / 序列：{player.level}。")
        if system.realm_order:
            pieces.append("主要层级：" + "、".join(system.realm_order[:6]) + "。")
        if system.paths:
            path_names = [path.name for path in system.paths[:4] if path.name]
            if path_names:
                pieces.append("主要路径：" + "、".join(path_names) + "。")
        if system.common_weapons:
            pieces.append("常见武器：" + "、".join(system.common_weapons[:4]) + "。")
        if system.special_resources or system.resource_types:
            resources = dedupe(list(system.special_resources) + list(system.resource_types))
            pieces.append("常见资源：" + "、".join(resources[:4]) + "。")
        return " ".join(pieces)

    def _deadline_brief(self, session: SessionState, event: EventTemplate) -> str:
        remaining = max(0, int(session.deadline_turn or 0) - int(session.turn_count or 0))
        if session.ended:
            return session.settlement_brief or "当前世界已结算。"
        if remaining <= 0:
            return "回合已经耗尽，必须立刻结算。"
        if clean_game_text(event.time_pressure):
            return f"{self._trim(clean_game_text(event.time_pressure), 40)} 还剩 {remaining} 轮。"
        return f"还剩 {remaining} 轮，必须在第 {session.deadline_turn} 轮前完成主目标。"

    def _situation_brief(
        self,
        session: SessionState,
        event: EventTemplate,
        *,
        last_story: str = "",
        npc_updates: Optional[List[str]] = None,
    ) -> str:
        pieces: List[str] = []
        if session.current_location:
            pieces.append(f"当前地点：{session.current_location}。")
        first_sentence = re.split(r"[。！？!?]", clean_game_text(last_story), maxsplit=1)[0].strip()
        if first_sentence:
            pieces.append(self._trim(first_sentence + "。", 80))
        clean_npc_updates = [self._trim(clean_game_text(item), 28) for item in (npc_updates or []) if clean_game_text(item)]
        if clean_npc_updates:
            pieces.append("局势变化：" + "、".join(clean_npc_updates[:2]) + "。")
        active = [name for name in (session.active_npcs or []) if name][:4]
        if active:
            pieces.append("关键人物：" + "、".join(active) + "。")
        if session.turn_count >= session.soft_climax_turn and not session.ended:
            pieces.append("事件正在逼近高潮，后续行动会更容易引发连锁反应。")
        return " ".join(piece for piece in pieces if piece).strip()

    def _next_step_brief(self, session: SessionState, event: EventTemplate) -> str:
        ideas = [self._trim(clean_game_text(item), 28) for item in (session.suggested_actions or []) if clean_game_text(item)]
        if ideas:
            if len(ideas) > 1:
                return f"优先考虑“{ideas[0]}”，如果局势恶化就转向“{ideas[1]}”。"
            return f"下一步建议：{ideas[0]}。"
        if event.success_conditions:
            return f"优先围绕“{self._trim(event.success_conditions[0], 32)}”推进。"
        if event.survival_goal:
            return f"至少先确保：{self._trim(event.survival_goal, 36)}。"
        return "先确认关键人物态度，再决定是试探、交涉还是直接出手。"

    def _variation_lens(self, session: SessionState | None, event: EventTemplate) -> str:
        seeds = ["紧张", "压迫", "试探", "反转", "博弈", "失控"]
        base = f"{getattr(session, 'session_id', '')}:{getattr(session, 'turn_count', 0)}:{event.event_id}"
        return seeds[sum(ord(ch) for ch in base) % len(seeds)]

    def _window_summary_card(self, knowledge, context: Dict[str, Any]) -> str:
        window_id = str(context.get("window_id", "") or "").strip()
        if not window_id:
            return ""
        window = next((item for item in knowledge.event_windows if item.window_id == window_id), None)
        if window is None:
            return ""
        parts = [window.title, window.summary, window.prelude_summary, window.consequence_summary, "；".join(window.key_conflicts[:4])]
        return " ".join(part.strip() for part in parts if str(part or "").strip())

    def _batch_summary_cards(self, knowledge, chunk_ids: List[str], stage: str = "") -> List[str]:
        if not chunk_ids:
            return []
        chunk_set = set(chunk_ids)
        ranked: List[tuple[int, Any]] = []
        for batch in knowledge.condensed.batch_summaries:
            overlap = [chunk_id for chunk_id in batch.chunk_ids if chunk_id in chunk_set]
            if not overlap:
                continue
            score = len(overlap) * 5
            if stage and batch.story_stage == stage:
                score += 4
            score += min(6, len(batch.key_events))
            score += min(4, len(batch.active_characters))
            ranked.append((score, batch))
        ranked.sort(key=lambda item: item[0], reverse=True)
        cards: List[str] = []
        for _, batch in ranked[:3]:
            parts = [f"批次 {batch.order}", batch.title, batch.summary, batch.story_progress, "；".join(batch.key_events[:4]), "；".join(batch.power_facts[:3])]
            text = " ".join(part.strip() for part in parts if str(part or "").strip())
            if text:
                cards.append(text)
        return cards

    def _stage_summary_card(self, knowledge, stage: str, chunk_ids: List[str]) -> str:
        selected = next((item for item in knowledge.condensed.stage_summaries if item.stage == stage), None)
        if selected is None and chunk_ids:
            chunk_set = set(chunk_ids)
            candidates: List[tuple[int, Any]] = []
            for item in knowledge.condensed.stage_summaries:
                overlap = len([chunk_id for chunk_id in item.chunk_ids if chunk_id in chunk_set])
                if overlap:
                    candidates.append((overlap, item))
            candidates.sort(key=lambda row: row[0], reverse=True)
            selected = candidates[0][1] if candidates else None
        if selected is None:
            return ""
        parts = [selected.title, selected.summary, selected.story_progress, "；".join(selected.key_conflicts[:4]), "；".join(selected.power_progression[:3])]
        return " ".join(part.strip() for part in parts if str(part or "").strip())

    def _partition_source_blocks(self, blocks: List[EventSourceBlock], *, target_chars: int = 1800) -> List[List[EventSourceBlock]]:
        groups: List[List[EventSourceBlock]] = []
        current: List[EventSourceBlock] = []
        current_size = 0
        for block in blocks:
            excerpt = (block.excerpt or "").strip()
            if not excerpt:
                continue
            if current and current_size + len(excerpt) > target_chars:
                groups.append(current)
                current = []
                current_size = 0
            current.append(block)
            current_size += len(excerpt)
        if current:
            groups.append(current)
        return groups

    async def _summarize_source_group(self, knowledge, event: EventTemplate, blocks: List[EventSourceBlock], lens: str) -> str:
        fallback = self._trim(" ".join((block.excerpt or "").strip() for block in blocks), 220)
        if not llm_client.is_ready():
            return fallback
        prompt = (
            f"请为《{knowledge.title}》事件《{event.name}》的一组原文证据做摘要。\n"
            f"视角：{lens}\n"
            "要求：只保留对当前事件推进最重要的信息，90 到 160 字。\n\n"
            + "\n".join((block.excerpt or "").strip() for block in blocks if (block.excerpt or "").strip())
        )
        temp, top_p = sample_generation_params("source_summary")
        text = await llm_client.generate(prompt, fallback=fallback, max_output_tokens=220, timeout_seconds=35, temperature=temp, top_p=top_p)
        return self._trim(text.strip() or fallback, 220)

    async def _story_frame(
        self,
        knowledge,
        event: EventTemplate,
        context: Dict[str, Any],
        *,
        session: SessionState | None = None,
    ) -> Dict[str, Any]:
        blocks = self._event_source_blocks(knowledge, event, context)
        lens = self._variation_lens(session, event)
        selected_chunk_ids = [block.chunk_id for block in blocks] or list(context.get("source_chunk_ids", []))
        hierarchy_cards = dedupe(
            [
                self._window_summary_card(knowledge, context),
                *self._batch_summary_cards(knowledge, selected_chunk_ids, str(context.get("stage", "") or event.stage or "").strip()),
                self._stage_summary_card(knowledge, str(context.get("stage", "") or event.stage or "").strip(), selected_chunk_ids),
            ]
        )
        if not blocks:
            fallback = self._trim(event.summary or event.trigger_context or event.name, 220)
            return {
                "lens": lens,
                "frame_title": event.name,
                "frame_summary": fallback,
                "prelude": context.get("prelude_summary", ""),
                "stakes": event.survival_goal or event.time_pressure or "",
                "anchor_chunk_ids": list(event.source_chunk_ids),
            }
        total_chars = sum(len((block.excerpt or "").strip()) for block in blocks)
        if total_chars <= 4200:
            group_summaries = list(hierarchy_cards) + [self._trim(" ".join((block.excerpt or "").strip() for block in blocks), 320)]
        else:
            groups = self._partition_source_blocks(blocks, target_chars=1800)
            group_summaries = list(hierarchy_cards)
            for group in groups[:4]:
                group_summaries.append(await self._summarize_source_group(knowledge, event, group, lens))
        fallback_frame = {
            "lens": lens,
            "frame_title": event.name,
            "frame_summary": self._trim(" / ".join(group_summaries), 260),
            "prelude": self._trim(context.get("prelude_summary", "") or context.get("summary", ""), 180),
            "stakes": self._trim(event.survival_goal or event.time_pressure or context.get("consequence_summary", ""), 120),
            "anchor_chunk_ids": [block.chunk_id for block in blocks[:6]],
        }
        if not llm_client.is_ready():
            return fallback_frame
        temp, top_p = sample_generation_params("story_frame")
        prompt = (
            f"请为《{knowledge.title}》事件《{event.name}》提炼剧情框架，只返回 JSON。\n"
            "JSON: {\"frame_title\":\"\",\"frame_summary\":\"\",\"prelude\":\"\",\"stakes\":\"\"}\n"
            "要求：聚焦当前切入点，不要写程序字段。\n\n"
            f"视角：{lens}\n"
            f"层级摘要：{json.dumps(hierarchy_cards, ensure_ascii=False)}\n"
            + "\n".join(f"{idx + 1}. {item}" for idx, item in enumerate(group_summaries))
        )
        raw = await llm_client.generate(
            prompt,
            fallback=json.dumps(fallback_frame, ensure_ascii=False),
            max_output_tokens=260,
            timeout_seconds=40,
            temperature=temp,
            top_p=top_p,
        )
        payload = parse_json_object(raw)
        return {
            "lens": lens,
            "frame_title": str(payload.get("frame_title") or fallback_frame["frame_title"]).strip(),
            "frame_summary": self._trim(str(payload.get("frame_summary") or fallback_frame["frame_summary"]).strip(), 260),
            "prelude": self._trim(str(payload.get("prelude") or fallback_frame["prelude"]).strip(), 180),
            "stakes": self._trim(str(payload.get("stakes") or fallback_frame["stakes"]).strip(), 120),
            "anchor_chunk_ids": fallback_frame["anchor_chunk_ids"],
        }

    async def _render_opening_scene(
        self,
        knowledge,
        event: EventTemplate,
        context: Dict[str, Any],
        player,
        *,
        session: SessionState | None = None,
    ) -> str:
        frame = await self._story_frame(knowledge, event, context, session=session)
        objective = clean_game_text(context.get("mission_brief")) or (session.quests.main if session else "") or self._trim(clean_game_text(event.immediate_goal), 72) or event.name
        location = event.related_locations[0] if event.related_locations else "事件现场"
        support = "、".join(dedupe(list(context.get("active_npcs", [])) + list(event.spawn_npcs) + list(event.involved_characters))[:5] or ["关键人物"])
        fallback = (
            f"你以“{player.identity}”的身份切入《{knowledge.title}》的重要事件《{event.name}》。"
            f"当前地点是{location}，与你直接相关的人物有{support}。"
            f"{frame['prelude'] or frame['frame_summary']} 你现在最需要做的是：{objective}"
        )
        if not llm_client.is_ready():
            return fallback
        temp, top_p = sample_generation_params("opening_scene")
        prompt = (
            f"为《{knowledge.title}》事件《{event.name}》写一段游戏开场正文。\n"
            "要求：320 到 520 字，中文，直接写给玩家看，不要出现程序字段名。\n"
            f"玩家身份：{player.identity}\n"
            f"玩家当前状态：{player.status_summary or player.identity or '事件参与者'}\n"
            f"地点：{location}\n"
            f"相关人物：{support}\n"
            f"剧情框架标题：{frame['frame_title']}\n"
            f"剧情框架摘要：{frame['frame_summary']}\n"
            f"前情：{frame['prelude']}\n"
            f"风险：{frame['stakes']}\n"
            f"当前主目标：{objective}"
        )
        text = await llm_client.generate(prompt, fallback=fallback, max_output_tokens=620, timeout_seconds=45, temperature=temp, top_p=top_p)
        return (text or fallback).strip()

    async def _generate_mission_bundle(self, knowledge, event: EventTemplate, context: Dict[str, Any]) -> tuple[str, List[str], str]:
        location = self._trim((event.related_locations or [context.get("location") or "事件地点"])[0], 24)
        lead_character = self._trim((event.involved_characters or event.spawn_npcs or ["关键人物"])[0], 24)
        deadline = self._trim(event.time_pressure or str(context.get("mission_deadline") or ""), 24)
        fallback_main = self._trim(clean_game_text(event.immediate_goal) or f"围绕《{event.name}》在 {location} 完成当前关键目标。", 72)
        fallback_side = dedupe(
            [
                self._trim(f"摸清 {lead_character} 与当前局势的关系。", 40),
                self._trim(f"确认 {location} 内最关键的线索或资源。", 40),
                self._trim(f"在 {deadline} 前避免被主要敌对方锁定。" if deadline else "尽量隐藏真实身份，避免局势失控。", 40),
            ]
        )[:3]
        fallback_hidden = self._trim(clean_game_text(event.survival_goal) or "在不暴露真实来历的前提下把事件推进到下一阶段。", 60)
        if not llm_client.is_ready():
            return fallback_main, fallback_side, fallback_hidden
        temp, top_p = sample_generation_params("story_frame")
        prompt = (
            "你是小说世界游戏的任务设计器。请只返回 JSON。\n"
            "目标：基于当前事件生成明确、可执行、像游戏任务一样的主线和支线。\n"
            "要求：\n"
            "1. main 必须是明确目标，不能写成“看看情况”或“围绕某人推进”。\n"
            "2. side_tasks 生成 1 到 3 条，每条都要具体。\n"
            "3. hidden 写成隐藏目标或风险目标。\n"
            "4. 所有任务都必须贴合当前事件，不要脱离小说设定。\n"
            'JSON schema: {"main":"","side_tasks":[""],"hidden":""}\n\n'
            f"小说：{knowledge.title}\n"
            f"事件：{event.name}\n"
            f"事件摘要：{event.summary}\n"
            f"地点：{location}\n"
            f"核心人物：{lead_character}\n"
            f"阶段：{context.get('stage') or event.stage}\n"
            f"目标类型：{event.objective_type}\n"
            f"目标对象：{event.objective_target}\n"
            f"时限：{deadline}\n"
            f"前情：{context.get('prelude_summary', '')}\n"
            f"后果压力：{context.get('consequence_summary', '') or event.survival_goal or ''}\n"
            f"场上人物：{json.dumps(list(context.get('active_npcs', []))[:6], ensure_ascii=False)}"
        )
        raw = await llm_client.generate(
            prompt,
            fallback=json.dumps({"main": fallback_main, "side_tasks": fallback_side, "hidden": fallback_hidden}, ensure_ascii=False),
            max_output_tokens=320,
            timeout_seconds=35,
            temperature=temp,
            top_p=top_p,
        )
        payload = parse_json_object(raw)
        main = self._trim(clean_game_text(payload.get("main")), 72) or fallback_main
        side_tasks = [self._trim(clean_game_text(item), 44) for item in (payload.get("side_tasks") if isinstance(payload.get("side_tasks"), list) else []) if self._trim(clean_game_text(item), 44)]
        side_tasks = dedupe(side_tasks)[:3] or fallback_side
        hidden = self._trim(clean_game_text(payload.get("hidden")), 60) or fallback_hidden
        return main, side_tasks, hidden

    def _fixed_round_cap(self, event: EventTemplate) -> int:
        importance = int(getattr(event, "importance_score", 50) or 50)
        complexity = 5 + min(3, importance // 35)
        if getattr(event, "time_pressure", ""):
            complexity += 1
        return max(5, min(8, complexity))

    def _fixed_mode_settlement(self, session: SessionState, event: EventTemplate) -> str:
        route_score = int(session.fixed_route_score or 0)
        main_score = int(session.quests.main_progress or 0)
        if route_score >= 3 and main_score >= 70:
            session.outcome = "good"
        elif route_score <= -2 or main_score < 45:
            session.outcome = "bad"
        else:
            session.outcome = "neutral"
        session.ended = True
        session.settlement_brief = self._settlement_summary(session, event)
        session.situation_brief = session.settlement_brief
        session.next_step_brief = "本局已结束，返回主神空间即可查看总结。"
        session.deadline_brief = "当前世界已结算。"
        return session.settlement_brief

    def _fixed_mode_panel_refresh(self, session: SessionState) -> None:
        if session.ended:
            session.next_step_brief = session.settlement_brief or "当前世界已结算。"
            session.deadline_brief = "固定模式已完成结算。"
            return
        if not session.fixed_turns:
            return
        cursor = max(0, min(session.fixed_turn_cursor, len(session.fixed_turns) - 1))
        turn = session.fixed_turns[cursor]
        session.situation_brief = clean_game_text(turn.brief) or session.situation_brief
        session.next_step_brief = "请在本轮三个固定选项中选择一个行动方向，系统会据此继续生成下一轮。"
        session.deadline_brief = self._trim(clean_game_text(turn.deadline_hint), 60) or f"必须在第 {session.deadline_turn} 轮前完成主目标。"
        session.suggested_actions = [self._trim(clean_game_text(item.label), 44) or f"选项 {index + 1}" for index, item in enumerate(turn.options)]

    def _apply_free_mode_turn_plan(self, session: SessionState) -> None:
        session.soft_climax_turn = self.FREE_MODE_SOFT_CLIMAX_TURN
        session.ideal_end_turn = self.FREE_MODE_IDEAL_END_TURN
        session.deadline_turn = self.FREE_MODE_DEADLINE_TURN

    def _finish_free_mode_session(self, session: SessionState, event: EventTemplate, outcome: str) -> str:
        session.outcome = outcome
        session.ended = True
        session.settlement_brief = self._settlement_summary(session, event)
        session.situation_brief = session.settlement_brief
        session.next_step_brief = "本局已结束，返回主神空间即可查看总结。"
        session.deadline_brief = "当前世界已结算。"
        self._append_history_record(session)
        return session.settlement_brief

    def _free_mode_advance_threshold(self, session: SessionState) -> int:
        turn_count = int(session.turn_count or 0)
        if turn_count >= self.FREE_MODE_IDEAL_END_TURN:
            return 35
        if turn_count >= self.FREE_MODE_SOFT_CLIMAX_TURN:
            return 50
        return 60

    def _fixed_option_defaults(self, event: EventTemplate, session: SessionState, round_index: int) -> List[FixedModeOption]:
        target = self._trim(event.objective_target or event.name or "关键目标", 24)
        location = self._trim((event.related_locations or [session.current_location or "事件现场"])[0], 24)
        lead_character = self._trim((event.involved_characters or event.spawn_npcs or ["关键人物"])[0], 24)
        total_rounds = max(5, int(session.deadline_turn or 6))
        if round_index <= 2:
            return [
                FixedModeOption(option_id=f"good-{round_index}", label=f"主动接触 {lead_character} 并争取站位", outcome_tag="good", result=f"你主动接近 {lead_character}，成功在 {location} 的局势里抢到先手。", main_delta=24, hidden_delta=8, risk=1),
                FixedModeOption(option_id=f"neutral-{round_index}", label=f"先摸清 {location} 的线索和威胁", outcome_tag="neutral", result=f"你没有急着表态，而是先把 {location} 的局势和可疑线索摸了一遍。", main_delta=16, hidden_delta=12, risk=1),
                FixedModeOption(option_id=f"bad-{round_index}", label=f"贸然对 {target} 采取强硬动作", outcome_tag="bad", result=f"你过早把动作做大，导致围绕 {target} 的局势提前失衡。", main_delta=12, hidden_delta=2, risk=3),
            ]
        if round_index >= total_rounds - 1:
            return [
                FixedModeOption(option_id=f"good-{round_index}", label=f"抓住时机一口气完成 {target}", outcome_tag="good", result=f"你抓住最后时机，强行把围绕 {target} 的关键目标推进到完成边缘。", main_delta=30, hidden_delta=10, risk=2),
                FixedModeOption(option_id=f"neutral-{round_index}", label="稳住局势并保住已有成果", outcome_tag="neutral", result="你没有冒险梭哈，而是选择把已经到手的筹码和情报稳住。", main_delta=18, hidden_delta=12, risk=1),
                FixedModeOption(option_id=f"bad-{round_index}", label="孤注一掷强闯核心冲突", outcome_tag="bad", result="你把局势推得过快，虽然撕开了一道口子，但也让失控风险迅速上升。", main_delta=14, hidden_delta=0, risk=3),
            ]
        return [
            FixedModeOption(option_id=f"good-{round_index}", label=f"联合 {lead_character} 推进关键节点", outcome_tag="good", result=f"你与 {lead_character} 形成短暂配合，成功把事件推进到更有利的位置。", main_delta=22, hidden_delta=6, risk=2),
            FixedModeOption(option_id=f"neutral-{round_index}", label=f"在 {location} 继续试探并补全情报", outcome_tag="neutral", result=f"你继续在 {location} 试探各方反应，补上了推进主线前还缺的一块信息。", main_delta=16, hidden_delta=10, risk=1),
            FixedModeOption(option_id=f"bad-{round_index}", label="被局势牵着走而失去主动", outcome_tag="bad", result="你没能掌控节奏，反而被局中人的动作带偏，导致推进效率明显下降。", main_delta=12, hidden_delta=2, risk=3),
        ]

    async def _generate_fixed_turn_dynamic(self, knowledge, event: EventTemplate, session: SessionState, *, round_index: int) -> FixedModeTurn:
        context = {
            "location": session.current_location,
            "source_chunk_ids": list(getattr(event, "source_chunk_ids", []) or []),
            "stage": getattr(event, "stage", ""),
            "prelude_summary": getattr(event, "trigger_context", "") or getattr(event, "summary", ""),
        }
        frame = await self._story_frame(knowledge, event, context, session=session)
        recent_story = self._trim(clean_game_text("\n".join(session.story_updates[-2:])), 180)
        fallback_options = self._fixed_option_defaults(event, session, round_index)
        fallback = FixedModeTurn(
            round_index=round_index,
            title=f"第 {round_index + 1} 轮",
            brief=self._trim(clean_game_text(frame.get("frame_summary") or event.summary or event.name), 120) or f"围绕《{event.name}》继续推进。",
            options=fallback_options,
            deadline_hint=f"必须在第 {session.deadline_turn} 轮前完成主目标。",
        )
        if not llm_client.is_ready():
            return fallback
        temperature, top_p = sample_generation_params("fixed_turn")
        prompt = (
            f"You are generating turn {round_index + 1} for a fixed-mode interactive fiction run in {knowledge.title}.\n"
            "Return JSON only.\n"
            "Write all fields in Chinese.\n"
            "Provide title, brief, deadline_hint, and exactly 3 options.\n"
            "Options must map to good / neutral / bad and be clearly different.\n"
            "Every option must include: option_id, label, outcome_tag, result, main_delta, hidden_delta, risk.\n"
            f"Event: {event.name}\n"
            f"Objective: {session.quests.main}\n"
            f"Current location: {session.current_location}\n"
            f"Recent story: {recent_story}\n"
            f"Frame summary: {frame.get('frame_summary', '')}\n"
            f"Prelude: {frame.get('prelude', '')}\n"
            f"Stakes: {frame.get('stakes', '')}\n"
            f"Active NPCs: {json.dumps(session.active_npcs[:5], ensure_ascii=False)}\n"
            'JSON schema: {"title":"","brief":"","deadline_hint":"","options":[{"option_id":"","label":"","outcome_tag":"good|neutral|bad","result":"","main_delta":0,"hidden_delta":0,"risk":0}]}'
        )
        raw = await llm_client.generate(
            prompt,
            fallback=json.dumps(fallback.model_dump(mode="json"), ensure_ascii=False),
            max_output_tokens=760,
            timeout_seconds=45,
            temperature=temperature,
            top_p=top_p,
        )
        payload = parse_json_object(raw)
        options_payload = payload.get("options") if isinstance(payload.get("options"), list) else []
        options: List[FixedModeOption] = []
        for index, item in enumerate(options_payload[:3]):
            if not isinstance(item, dict):
                continue
            tag = str(item.get("outcome_tag", "neutral")).strip().lower()
            if tag not in {"good", "neutral", "bad"}:
                tag = "neutral"
            label = self._trim(clean_game_text(item.get("label")), 44)
            result = self._trim(clean_game_text(item.get("result")), 220)
            if not label or not result:
                continue
            options.append(
                FixedModeOption(
                    option_id=str(item.get("option_id") or f"fixed-{round_index}-{index}"),
                    label=label,
                    outcome_tag=tag,
                    result=result,
                    main_delta=max(20, min(90, int(item.get("main_delta", 10) or 10) * 2)),
                    hidden_delta=max(8, min(60, int(item.get("hidden_delta", 4) or 4) * 2)),
                    risk=max(0, min(3, int(item.get("risk", 1) or 1))),
                )
            )
        if len(options) != 3:
            return fallback
        title = self._trim(clean_game_text(payload.get("title")), 28) or fallback.title
        brief = self._trim(clean_game_text(payload.get("brief")), 320) or fallback.brief
        deadline_hint = self._trim(clean_game_text(payload.get("deadline_hint")), 60) or fallback.deadline_hint
        signatures = {normalize_action_signature(item.label) for item in options}
        if len(signatures) != 3:
            return fallback
        return FixedModeTurn(round_index=round_index, title=title, brief=brief, options=options, deadline_hint=deadline_hint)

    async def _ensure_fixed_turn_dynamic(self, knowledge, event: EventTemplate, session: SessionState) -> FixedModeTurn:
        if session.fixed_turn_cursor < len(session.fixed_turns):
            return session.fixed_turns[session.fixed_turn_cursor]
        round_index = session.fixed_turn_cursor + 1
        turn = await self._generate_fixed_turn_dynamic(knowledge, event, session, round_index=round_index)
        session.fixed_turns.append(turn)
        return turn

    def _fixed_mode_opening(self, knowledge, event: EventTemplate, session: SessionState) -> str:
        first_turn = session.fixed_turns[0] if session.fixed_turns else FixedModeTurn(round_index=1, title="第 1 轮", brief="局势已经展开。", options=[], deadline_hint="")
        return (
            f"你已进入《{knowledge.title}》的固定模式事件《{event.name}》。"
            f"你需要在 {session.deadline_turn} 轮内完成主目标：{session.quests.main}。"
            f"当前地点是 {session.current_location or '事件现场'}。"
            f"第 1 轮局势：{first_turn.brief}"
        )

    def _match_fixed_option_dynamic(self, session: SessionState, action: str):
        if not session.fixed_turns:
            return None
        cursor = max(0, min(session.fixed_turn_cursor, len(session.fixed_turns) - 1))
        turn = session.fixed_turns[cursor]
        normalized = (action or "").strip()
        if not normalized:
            return None
        for option in turn.options:
            if normalized == option.label or normalized == option.option_id:
                return option
        return None

    async def _build_session(self, knowledge, event: EventTemplate, context: Dict[str, Any]) -> GameStartResponse:
        run_mode = normalize_run_mode(context.get("run_mode", "free"))
        player_task = asyncio.create_task(self._pick_player_profile(knowledge, event))
        mission_task = asyncio.create_task(self._generate_mission_bundle(knowledge, event, context))
        player = await player_task
        mission_main, side_tasks, hidden_goal = await mission_task
        npc_cards = self._extract_npc_cards(knowledge, event, context)
        session = SessionState(
            session_id=str(uuid.uuid4()),
            novel_id=knowledge.novel_id,
            run_mode=run_mode,
            node_index=0,
            updated_at=now(),
            player=player,
            quests=QuestState(main=mission_main, hidden=hidden_goal),
            active_npcs=dedupe(list(context.get("active_npcs", [])) + list(event.spawn_npcs) + list(event.involved_characters[:4])),
            current_event_id=event.event_id,
            current_event_name=event.name,
            current_event_stage=context.get("stage") or event.stage,
            current_event_summary=event.summary,
            current_location=(event.related_locations[0] if event.related_locations else ""),
            current_node_id=context.get("node_id", ""),
            current_window_id=context.get("window_id", ""),
            current_history_event_id=event.event_id,
            current_chapter_range=context.get("chapter_range", ""),
            current_story_stage=context.get("stage") or event.stage,
            event_source_title=f"{knowledge.title} / {event.name}",
            background_brief=self._build_background_brief(knowledge, event, context),
            player_brief=self._build_player_brief(player),
            power_brief=self._build_power_brief(knowledge, player),
            mission_brief=mission_main,
            side_tasks=side_tasks,
            suggested_actions=[],
            story_updates=[],
            action_results=[],
            npc_results=[],
            dm_history=[],
            group_messages=[],
            story_summaries=[],
        )
        session.event_source_blocks = self._event_source_blocks(knowledge, event, context)
        session.npc_profiles = await npc_agent.build_profiles(session, npc_cards, knowledge)
        session.active_npcs = dedupe([profile.name for profile in session.npc_profiles if profile.availability == "active"])
        npc_agent.initialize_memories(session)
        if run_mode == "fixed":
            round_cap = self._fixed_round_cap(event)
            session.fixed_turns = []
            session.fixed_turn_cursor = 0
            session.fixed_route_score = 0
            session.turn_count = 0
            session.soft_climax_turn = max(3, round_cap - 2)
            session.ideal_end_turn = round_cap
            session.deadline_turn = round_cap
            await self._ensure_fixed_turn_dynamic(knowledge, event, session)
            self._fixed_mode_panel_refresh(session)
            opening_scene = self._fixed_mode_opening(knowledge, event, session)
        else:
            self._apply_free_mode_turn_plan(session)
            opening_scene = await self._render_opening_scene(knowledge, event, context, player, session=session)
            session.situation_brief = self._situation_brief(session, event, last_story=opening_scene)
            session.next_step_brief = self._next_step_brief(session, event)
            session.deadline_brief = self._deadline_brief(session, event)
        session.story_updates.append(opening_scene)
        session.story_summaries.append(self._trim(opening_scene, 220))
        public_seed = dedupe(list(context.get("public_channel_context", [])) + list(event.public_channel_seed))
        for message in public_seed[:3]:
            session.group_messages.append(GroupMessage(speaker="系统", content=message))
        seeded = await npc_agent.seed_opening_messages(session, "\n".join([block.excerpt for block in session.event_source_blocks[:2]]))
        session.group_messages.extend(seeded)
        if run_mode == "fixed":
            fixed_turn = session.fixed_turns[0] if session.fixed_turns else None
            session.suggested_actions = session.suggested_actions or ([option.label for option in fixed_turn.options[:3]] if fixed_turn else [])
        else:
            session.suggested_actions = await npc_agent.suggest_actions(session)
        self._persist_session(session)
        return GameStartResponse(session=session, opening_scene=opening_scene)

    async def start_game(self, req: GameStartRequest) -> GameStartResponse:
        knowledge = self._choose_world(req.novel_id)
        event, context = self._select_event_and_context(knowledge)
        context["run_mode"] = normalize_run_mode(req.run_mode)
        return await self._build_session(knowledge, event, context)

    async def start_random_game(self, req: GameStartRequest | None = None) -> GameStartResponse:
        req = req or GameStartRequest()
        knowledge = self._choose_world(req.novel_id)
        event, context = self._select_event_and_context(knowledge)
        context["run_mode"] = normalize_run_mode(req.run_mode)
        return await self._build_session(knowledge, event, context)

    async def start_random_game_stream(self, req: GameStartRequest | None = None) -> AsyncIterator[bytes]:
        req = req or GameStartRequest()
        knowledge = self._choose_world(req.novel_id)
        yield ndjson({"type": "stage", "message": f"正在选择世界：{knowledge.title}"})
        event, context = self._select_event_and_context(knowledge)
        context["run_mode"] = normalize_run_mode(req.run_mode)
        yield ndjson({"type": "stage", "message": f"正在锁定事件：{event.name}", "event": event.name})
        yield ndjson({"type": "stage", "message": "正在生成角色、任务和开场剧情..."})
        response = await self._build_session(knowledge, event, context)
        yield ndjson({"type": "done", "session": response.session.model_dump(mode="json"), "opening_scene": response.opening_scene})

    def _format_action_result(self, action: str, choice, main_gain: int, hidden_gain: int) -> str:
        intent_map = {"investigate": "调查", "talk": "交涉", "combat": "战斗", "protect": "保护", "sneak": "潜入"}
        intent_label = intent_map.get(getattr(choice, "intent", ""), getattr(choice, "intent", "行动"))
        return "\n".join(
            [
                f"本轮行动：{action}",
                f"行动性质：{intent_label}",
                f"风险等级：{getattr(choice, 'risk', 0)}",
                f"主线推进：+{main_gain}",
                f"隐藏推进：+{hidden_gain}",
            ]
        )

    async def _apply_free_action(self, session_id: str, action: str) -> ActionResponse:
        session = self.get_session(session_id)
        knowledge = self.knowledge_index.novels[session.novel_id]
        event = self._current_event(session, knowledge)
        rag = self.rags[knowledge.novel_id]
        contexts = self._retrieval_context(session, knowledge, event, query=f"{session.current_event_name} {session.current_location} {action}", usable_for="action_validation", layer="event")
        turn = await agent_runtime.resolve_turn(action, session, contexts, knowledge=knowledge, rag=rag, current_event=event)
        if not turn.accepted:
            result = turn.rejection_reason or "当前行动在该事件下无法成立。"
            session.action_results.append(result)
            session.suggested_actions = turn.suggestions
            self._persist_session(session)
            return ActionResponse(story_update="", action_result=result, npc_updates=[], accepted=False, suggestions=turn.suggestions, session=session, retrieved_context=contexts)
        session.node_index += 1
        session.turn_count += 1
        main_gain = max(0, int(turn.main_delta) * 2)
        hidden_gain = max(0, int(turn.hidden_delta) * 2)
        previous_main_progress = int(session.quests.main_progress or 0)
        previous_hidden_progress = int(session.quests.hidden_progress or 0)
        session.quests.main_progress = max(0, min(100, previous_main_progress + main_gain))
        session.quests.hidden_progress = max(0, min(100, previous_hidden_progress + hidden_gain))
        applied_main_gain = int(session.quests.main_progress or 0) - previous_main_progress
        applied_hidden_gain = int(session.quests.hidden_progress or 0) - previous_hidden_progress
        session.story_updates.append(turn.narration)
        session.story_summaries.append(self._trim(turn.narration, 220))
        session.action_results.append(self._format_action_result(action, turn.choice, applied_main_gain, applied_hidden_gain))
        session.situation_brief = self._situation_brief(session, event, last_story=turn.narration)
        npc_updates = await npc_agent.advance_public_state(session, action, turn_narration=turn.narration, director_notes=turn.director_notes, retrieved_context="\n".join(contexts))
        group_entries, dm_pushes, deliberation_updates = await npc_agent.deliberate_after_action(
            session,
            trigger_message=action,
            context_text="\n".join(contexts),
            turn_narration=turn.narration,
        )
        session.group_messages.extend(group_entries)
        session.dm_history.extend(dm_pushes)
        if deliberation_updates:
            npc_updates.extend(deliberation_updates)
        if group_entries:
            npc_updates.extend([f"{entry.speaker} 在公开频道表态：{self._trim(entry.content, 36)}" for entry in group_entries[:2]])
        if dm_pushes:
            npc_updates.extend([f"收到 NPC 私聊：{self._trim(item, 40)}" for item in dm_pushes[:1]])
        session.npc_results.extend(npc_updates)
        session.suggested_actions = turn.suggestions or await npc_agent.suggest_actions(session)
        session.next_step_brief = self._next_step_brief(session, event)
        session.deadline_brief = self._deadline_brief(session, event)
        if not session.player.alive:
            settlement = self._finish_free_mode_session(session, event, outcome="dead")
            turn.narration = f"{turn.narration}\n\n{settlement}"
            session.story_updates[-1] = turn.narration
            session.story_summaries[-1] = self._trim(turn.narration, 220)
        elif session.turn_count >= int(session.deadline_turn or self.FREE_MODE_DEADLINE_TURN):
            outcome = "success" if int(session.quests.main_progress or 0) >= 100 else "settled"
            settlement = self._finish_free_mode_session(session, event, outcome=outcome)
            turn.narration = f"{turn.narration}\n\n{settlement}"
            session.story_updates[-1] = turn.narration
            session.story_summaries[-1] = self._trim(turn.narration, 220)
        self._persist_session(session)
        return ActionResponse(
            story_update=turn.narration,
            turn_summary=session.story_summaries[-1],
            situation_update=session.situation_brief,
            next_step=session.next_step_brief,
            action_result=session.action_results[-1],
            npc_updates=npc_updates,
            accepted=True,
            suggestions=session.suggested_actions,
            session=session,
            retrieved_context=contexts,
        )

    async def _apply_fixed_action(self, session_id: str, action: str) -> ActionResponse:
        session = self.get_session(session_id)
        knowledge = self.knowledge_index.novels[session.novel_id]
        event = self._current_event(session, knowledge)
        if session.ended:
            return ActionResponse(
                story_update="",
                turn_summary="",
                situation_update=session.situation_brief,
                next_step=session.next_step_brief,
                action_result=session.settlement_brief or "本局已经结束。",
                npc_updates=[],
                accepted=False,
                suggestions=[],
                session=session,
                retrieved_context=[block.excerpt for block in session.event_source_blocks[:3] if block.excerpt],
            )
        await self._ensure_fixed_turn_dynamic(knowledge, event, session)
        option = self._match_fixed_option_dynamic(session, action)
        if option is None:
            self._fixed_mode_panel_refresh(session)
            return ActionResponse(
                story_update="",
                turn_summary="",
                situation_update=session.situation_brief,
                next_step=session.next_step_brief,
                action_result="固定模式下只能从当前推荐行动中选择一项。",
                npc_updates=[],
                accepted=False,
                suggestions=session.suggested_actions,
                session=session,
                retrieved_context=[block.excerpt for block in session.event_source_blocks[:3] if block.excerpt],
            )
        session.turn_count += 1
        session.node_index += 1
        session.fixed_route_score += {"good": 2, "neutral": 0, "bad": -2}.get(option.outcome_tag, 0)
        main_gain = max(0, int(option.main_delta or 0) * 2)
        hidden_gain = max(0, int(option.hidden_delta or 0) * 2)
        previous_main_progress = int(session.quests.main_progress or 0)
        previous_hidden_progress = int(session.quests.hidden_progress or 0)
        session.quests.main_progress = max(0, min(100, previous_main_progress + main_gain))
        session.quests.hidden_progress = max(0, min(100, previous_hidden_progress + hidden_gain))
        applied_main_gain = int(session.quests.main_progress or 0) - previous_main_progress
        applied_hidden_gain = int(session.quests.hidden_progress or 0) - previous_hidden_progress
        story_update = option.result
        outcome_label = {"good": "正面推进", "neutral": "稳妥推进", "bad": "冒险失控"}.get(option.outcome_tag, "局势变化")
        action_result = "\n".join([f"本轮行动：{option.label}", f"行动结果：{outcome_label}", f"主线推进：+{applied_main_gain}", f"隐藏推进：+{applied_hidden_gain}", f"风险等级：{option.risk}"])
        session.action_results.append(action_result)
        session.story_updates.append(story_update)
        session.story_summaries.append(self._trim(story_update, 220))
        npc_updates = [f"局势变化：{self._trim(story_update, 56)}", f"当前回合：{session.turn_count} / {session.deadline_turn}"]
        group_entries, dm_pushes, deliberation_updates = await npc_agent.deliberate_after_action(
            session,
            trigger_message=f"{option.label}\n{story_update}",
            context_text=story_update,
            turn_narration=story_update,
        )
        if group_entries:
            session.group_messages.extend(group_entries)
            npc_updates.extend([f"{entry.speaker} 在公共频道发言：{self._trim(entry.content, 36)}" for entry in group_entries[:3]])
        if dm_pushes:
            session.dm_history.extend(dm_pushes)
            npc_updates.extend([f"收到 NPC 私聊：{self._trim(item, 40)}" for item in dm_pushes[:2]])
        if deliberation_updates:
            npc_updates.extend(deliberation_updates[:3])
        session.npc_results.extend(npc_updates)
        session.fixed_turn_cursor += 1
        suggestions: List[str] = []
        if session.turn_count >= session.deadline_turn or session.quests.main_progress >= 100:
            settlement = self._fixed_mode_settlement(session, event)
            story_update = f"{story_update}\n\n{settlement}"
            session.story_updates.append(settlement)
            session.story_summaries.append(self._trim(settlement, 220))
            self._append_history_record(session)
        else:
            advanced = await self._advance_session_via_history_graph(session, knowledge, outcome_tag=option.outcome_tag)
            if advanced and not session.ended:
                event = self._current_event(session, knowledge)
            await self._ensure_fixed_turn_dynamic(knowledge, event, session)
            self._fixed_mode_panel_refresh(session)
            suggestions = session.suggested_actions
        self._persist_session(session)
        return ActionResponse(
            story_update=story_update,
            turn_summary=session.story_summaries[-1] if session.story_summaries else "",
            situation_update=session.situation_brief,
            next_step=session.next_step_brief,
            action_result=action_result,
            npc_updates=npc_updates,
            accepted=True,
            suggestions=suggestions,
            session=session,
            retrieved_context=[block.excerpt for block in session.event_source_blocks[:3] if block.excerpt],
        )

    async def apply_action(self, session_id: str, action: str) -> ActionResponse:
        session = self.get_session(session_id)
        if session.run_mode == "fixed":
            return await self._apply_fixed_action(session_id, action)
        response = await self._apply_free_action(session_id, action)
        session = response.session
        if session.ended:
            return response
        knowledge = self.knowledge_index.novels[session.novel_id]
        advance_threshold = self._free_mode_advance_threshold(session)
        if response.accepted and int(session.quests.main_progress or 0) >= advance_threshold:
            advanced = await self._advance_session_via_history_graph(session, knowledge, outcome_tag="neutral")
            if advanced:
                response.session = session
                response.situation_update = session.situation_brief
                response.next_step = session.next_step_brief
                response.suggestions = session.suggested_actions
                response.story_update = "\n\n".join([response.story_update, session.story_updates[-1]]).strip()
        return response

    async def action_event_stream(self, session_id: str, action: str) -> AsyncIterator[bytes]:
        yield ndjson({"type": "status", "message": "正在处理本轮行动..."})
        response = await self.apply_action(session_id, action)
        if not response.accepted:
            yield ndjson({"type": "rejected", "session": response.session.model_dump(mode="json"), "message": response.action_result})
            return
        if response.story_update:
            yield ndjson({"type": "story-chunk", "content": response.story_update})
        yield ndjson({"type": "done", "session": response.session.model_dump(mode="json")})
