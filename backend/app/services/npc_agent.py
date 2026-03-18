from __future__ import annotations

import asyncio
import json
import re
from typing import Dict, List, Optional, Tuple

from app.models.schemas import CharacterCard, GroupMessage, NpcMemoryState, NpcProfile, NovelKnowledge, SessionState
from app.runtime_logs import log_runtime
from app.services.memory_service import memory_service
from app.services.skills import SkillExecutionContext, runtime_skill_hub

UNKNOWN_LEVELS = {"", "未知", "未知境界", "未知序列", "待确认"}


def _dump_json(data: object) -> str:
    return json.dumps(data, ensure_ascii=False)


def _clamp(value: int, low: int = -100, high: int = 100) -> int:
    return max(low, min(high, value))


def _normalize_text(value: str) -> str:
    return re.sub(r"\s+", "", str(value or "").strip()).lower()


class NpcAgent:
    PROACTIVE_DM_TRUST_THRESHOLD = 8
    PROACTIVE_DM_INTIMACY_THRESHOLD = 6
    DELIBERATION_PARTICIPANT_LIMIT = 3
    PROACTIVE_DM_MIN_TURN_GAP = 2

    def _power_alias_map(self, knowledge: NovelKnowledge | None) -> Dict[str, str]:
        if knowledge is None:
            return {}
        mapping: Dict[str, str] = {}
        power_system = knowledge.power_system
        for realm in power_system.realms:
            if realm.name:
                mapping[_normalize_text(realm.name)] = realm.name
            for alias in power_system.realm_aliases.get(realm.name, []):
                if alias:
                    mapping[_normalize_text(alias)] = realm.name
        for realm_name in power_system.realm_order:
            if realm_name:
                mapping.setdefault(_normalize_text(realm_name), realm_name)
        return mapping

    def _canonicalize_level(self, value: str, knowledge: NovelKnowledge | None) -> str:
        text = str(value or "").strip()
        if not text or text in UNKNOWN_LEVELS:
            return ""
        if knowledge is None:
            return text
        alias_map = self._power_alias_map(knowledge)
        normalized = _normalize_text(text)
        if normalized in alias_map:
            canonical = alias_map[normalized]
            return text if canonical in text else canonical
        for realm in knowledge.power_system.realms:
            if not realm.name:
                continue
            if realm.name in text:
                return text
            aliases = knowledge.power_system.realm_aliases.get(realm.name, [])
            if any(alias and alias in text for alias in aliases):
                return realm.name
        return text

    def _graph_level(self, card: CharacterCard, knowledge: NovelKnowledge | None) -> str:
        if knowledge is None or not knowledge.world_graph.nodes:
            return ""
        graph = knowledge.world_graph
        node_by_id = {node.entity_id: node for node in graph.nodes}
        candidate_names = [card.name, *card.aliases]
        character_node = None
        for name in candidate_names:
            entity_id = graph.alias_to_entity.get(name)
            node = node_by_id.get(entity_id or "")
            if node and node.entity_type == "character":
                character_node = node
                break
        if character_node is None:
            normalized_names = {_normalize_text(name) for name in candidate_names if name}
            for node in graph.nodes:
                if node.entity_type != "character":
                    continue
                values = [node.name, node.canonical_name, *node.aliases]
                if any(_normalize_text(value) in normalized_names for value in values if value):
                    character_node = node
                    break
        if character_node is None:
            return ""
        for key in ("canonical_power", "level", "realm", "sequence"):
            value = self._canonicalize_level(character_node.attributes.get(key, ""), knowledge)
            if value:
                return value
        for edge in graph.edges:
            if edge.source_id != character_node.entity_id or edge.relation not in {"AT_REALM", "AT_SEQUENCE", "ON_PATH"}:
                continue
            target = node_by_id.get(edge.target_id)
            if target is None:
                continue
            if target.entity_type == "power_realm":
                return self._canonicalize_level(target.canonical_name or target.name, knowledge)
            if target.entity_type == "power_path":
                path_name = target.canonical_name or target.name
                if path_name:
                    return path_name
        return ""

    def _representative_level(self, card: CharacterCard, knowledge: NovelKnowledge | None) -> str:
        if knowledge is None:
            return ""
        candidate_names = {card.name, *card.aliases}
        for realm in knowledge.power_system.realms:
            if not realm.name:
                continue
            if any(name and name in candidate_names for name in realm.common_representatives):
                return realm.name
        return ""

    def _text_level(self, card: CharacterCard, knowledge: NovelKnowledge | None) -> str:
        text = " ".join(
            part for part in [card.identity, card.detailed_background, card.current_status, card.role] if part
        )
        if not text:
            return ""
        alias_map = self._power_alias_map(knowledge)
        if alias_map:
            for alias, canonical in sorted(alias_map.items(), key=lambda item: len(item[0]), reverse=True):
                pretty_alias = alias
                if pretty_alias and pretty_alias in _normalize_text(text):
                    return canonical
        sequence_match = re.search(r"序列\s*[0-9]+", text)
        if sequence_match:
            return sequence_match.group(0).replace(" ", "")
        return ""

    def _infer_level(self, card: CharacterCard, knowledge: NovelKnowledge | None = None) -> str:
        for candidate in [card.canonical_power, card.level]:
            value = self._canonicalize_level(candidate, knowledge)
            if value and value not in UNKNOWN_LEVELS:
                return value
        for resolver in (self._graph_level, self._representative_level, self._text_level):
            value = resolver(card, knowledge)
            if value and value not in UNKNOWN_LEVELS:
                return value
        return "待确认"

    def _profile_title(self, card: CharacterCard, index: int) -> str:
        for value in [card.role, card.identity, card.faction]:
            text = (value or "").strip()
            if text:
                return text
        return f"关键角色{index}"

    def _profile_identity(self, card: CharacterCard) -> str:
        parts = []
        if card.faction:
            parts.append(card.faction)
        if card.identity:
            parts.append(card.identity)
        if card.detailed_background:
            parts.append(card.detailed_background[:120])
        return " / ".join(parts) or "关键角色"

    def _profile_status(self, card: CharacterCard, active: bool) -> str:
        if card.current_status:
            return card.current_status
        return "正在事件现场活动" if active else "暂时不在事件现场"

    def _public_goal(self, card: CharacterCard, event_id: str) -> str:
        goals = card.event_goals.get(event_id, []) if card.event_goals else []
        if goals:
            return goals[0]
        if card.goals:
            return card.goals[0]
        return "观察局势并等待关键机会"

    def _ensure_memories(self, session: SessionState) -> None:
        names = {profile.name for profile in session.npc_profiles}
        for profile in session.npc_profiles:
            if profile.name not in session.npc_memories:
                session.npc_memories[profile.name] = NpcMemoryState(
                    npc_name=profile.name,
                    last_seen_status=profile.status,
                    last_seen_node=session.node_index,
                )
        for name in list(session.npc_memories.keys()):
            if name not in names:
                session.npc_memories.pop(name, None)

    def _profile_prompt(self, session: SessionState, profile: NpcProfile) -> str:
        npc_memory = memory_service.read_npc_memory(session.session_id, profile.name)
        return (
            f"NPC 档案：{_dump_json(profile.model_dump())}\n"
            f"NPC 记忆：{_dump_json(session.npc_memories[profile.name].model_dump())}\n"
            f"NPC markdown 记忆：{npc_memory}\n"
            f"玩家身份：{session.player.name} / {session.player.identity} / {session.player.level}\n"
            f"玩家状态：{session.player.status_summary}\n"
            "玩家设定：玩家是当前事件中的新身份介入者，不是原著主角，不会自动继承原著主角的人际关系、宿命、师门辈分或专属待遇。\n"
            "关系约束：除非本局已经通过剧情、私聊记录、公共互动或玩家当前身份明确建立关系，否则不要把玩家当成旧识、师兄师姐、宿命之人、恋人、继承人，或任何原著主角的替身。\n"
            "称呼约束：优先使用“你”或基于玩家当前身份的中性称呼，不要直接把玩家叫成其他原著角色的名字，也不要套用原著主角的专属称呼。\n"
            f"背景：{session.background_brief}\n"
            f"当前事件：{session.current_event_name} / {session.current_event_summary}\n"
            f"最近剧情：{' '.join(session.story_updates[-5:])}\n"
            f"群聊历史：{' '.join([msg.speaker + ':' + msg.content for msg in session.group_messages[-8:]])}\n"
            f"私聊历史：{' '.join([entry for entry in session.dm_history[-10:] if profile.name in entry])}\n"
        )

    def initialize_memories(self, session: SessionState) -> None:
        self._ensure_memories(session)

    def _last_proactive_dm_turn(self, session: SessionState) -> int:
        latest = -10**9
        for memory in session.npc_memories.values():
            for note in memory.private_notes:
                if not str(note or "").startswith("proactive_dm_turn:"):
                    continue
                try:
                    latest = max(latest, int(str(note).split(":", 1)[1]))
                except Exception:
                    continue
        return latest

    def _has_proactive_dm_window(self, session: SessionState) -> bool:
        last_turn = self._last_proactive_dm_turn(session)
        if last_turn < 0:
            return True
        return int(session.turn_count or 0) - last_turn >= self.PROACTIVE_DM_MIN_TURN_GAP

    def _is_proactive_dm_moment(self, session: SessionState, trigger_message: str = "", turn_narration: str = "", private_reason: str = "") -> bool:
        turn_count = int(session.turn_count or 0)
        if turn_count <= 1:
            return False
        text = " ".join([trigger_message or "", turn_narration or "", private_reason or ""])
        high_signal_tokens = [
            "合作", "救", "结盟", "秘密", "私下", "暴露", "背叛", "追杀", "刺杀", "仪式",
            "线索", "真相", "突破", "重伤", "失控", "交易", "单独", "今晚", "马上",
        ]
        has_high_signal = any(token in text for token in high_signal_tokens)
        near_climax = turn_count >= max(3, int(session.soft_climax_turn or 0))
        progress_high = int(session.quests.main_progress or 0) >= 45 or int(session.quests.hidden_progress or 0) >= 35
        return has_high_signal or near_climax or progress_high

    async def build_profiles(
        self,
        session: SessionState,
        raw_characters: List[CharacterCard],
        knowledge: NovelKnowledge | None = None,
    ) -> List[NpcProfile]:
        profiles: List[NpcProfile] = []
        spawn_names = set(session.active_npcs)
        for index, card in enumerate(raw_characters[:8], start=1):
            active = not spawn_names or card.name in spawn_names or index <= 4
            profiles.append(
                NpcProfile(
                    name=card.name,
                    title=self._profile_title(card, index),
                    identity=self._profile_identity(card),
                    level=self._infer_level(card, knowledge),
                    status=self._profile_status(card, active),
                    personality=card.personality or card.speech_style or "谨慎",
                    public_goal=self._public_goal(card, session.current_event_id),
                    secret=(card.secret_knowledge[0] if card.secret_knowledge else (card.hidden_traits[0] if card.hidden_traits else "")),
                    availability="active" if active else "offstage",
                    can_private_chat=active,
                )
            )
        log_runtime(
            "npc_profiles_built",
            session_id=session.session_id,
            event_id=session.current_event_id,
            raw_character_names=[card.name for card in raw_characters[:8]],
            profiles=[
                {
                    "name": profile.name,
                    "title": profile.title,
                    "level": profile.level,
                    "availability": profile.availability,
                }
                for profile in profiles
            ],
        )
        return profiles

    async def private_reply(self, session: SessionState, npc_name: str, message: str, context_text: str) -> str:
        self._ensure_memories(session)
        profile = next((item for item in session.npc_profiles if item.name == npc_name), None)
        if profile is None:
            return "当前找不到这个角色。"
        memory = session.npc_memories[profile.name]
        context_text = (
            "玩家不是原著主角，而是当前事件里的新身份介入者。\n"
            f"玩家身份：{session.player.name} / {session.player.identity} / {session.player.level}\n"
            f"玩家状态：{session.player.status_summary}\n"
            "关系约束：除非本局已经通过剧情、私聊记录或当前身份明确建立关系，否则不要把玩家当成旧识、师门核心、恋人、血亲、宿命之人或原著主角的替身。\n"
            "称呼约束：优先用“你”或基于玩家当前身份的中性称呼，不要直接套用原著主角的专属称呼。\n"
            f"{context_text}"
        )
        log_runtime(
            "npc_private_start",
            session_id=session.session_id,
            event_id=session.current_event_id,
            npc_name=npc_name,
            message=(message or "")[:160],
            context_chars=len(context_text or ""),
        )
        reply = await runtime_skill_hub.npc_private_chat.run(
            SkillExecutionContext(session=session, message=message, context_text=context_text),
            profile=profile,
            memory=memory,
            session=session,
            message=message,
            context_text=context_text,
            base_prompt=self._profile_prompt(session, profile),
        )
        memory.recent_private_dialogues.extend([f"玩家: {message}", f"{profile.name}: {reply}"])
        memory.recent_private_dialogues = memory.recent_private_dialogues[-10:]
        memory.trust = _clamp(memory.trust + 2)
        memory.intimacy = _clamp(memory.intimacy + 1)
        memory.last_seen_status = profile.status
        memory.last_seen_node = session.node_index
        log_runtime(
            "npc_private_done",
            session_id=session.session_id,
            event_id=session.current_event_id,
            npc_name=npc_name,
            reply_chars=len(reply or ""),
        )
        return (reply or "").strip()

    async def group_reply(self, session: SessionState, trigger_message: str, context_text: str) -> List[GroupMessage]:
        self._ensure_memories(session)
        active_profiles = [item for item in session.npc_profiles if item.availability == "active"][:3]
        log_runtime(
            "npc_group_start",
            session_id=session.session_id,
            event_id=session.current_event_id,
            trigger=(trigger_message or "")[:160],
            context_chars=len(context_text or ""),
            active_npcs=[profile.name for profile in active_profiles],
        )
        tasks = [
            runtime_skill_hub.group_channel.run(
                SkillExecutionContext(session=session, message=trigger_message, context_text=context_text),
                profile=profile,
                memory=session.npc_memories[profile.name],
                session=session,
                trigger_message=trigger_message,
                context_text=context_text,
                base_prompt=self._profile_prompt(session, profile),
            )
            for profile in active_profiles
        ]
        raw_replies = await asyncio.gather(*tasks, return_exceptions=True) if tasks else []
        entries: List[GroupMessage] = []
        for profile, raw_reply in zip(active_profiles, raw_replies):
            if isinstance(raw_reply, Exception):
                continue
            reply = (raw_reply or "").strip()
            if not reply:
                continue
            memory = session.npc_memories[profile.name]
            entries.append(GroupMessage(speaker=profile.name, content=reply))
            memory.recent_public_observations.append(reply)
            memory.recent_public_observations = memory.recent_public_observations[-10:]
            memory.last_seen_status = profile.status
        log_runtime(
            "npc_group_done",
            session_id=session.session_id,
            event_id=session.current_event_id,
            entry_speakers=[entry.speaker for entry in entries],
            entry_count=len(entries),
        )
        return entries

    async def suggest_actions(self, session: SessionState) -> List[str]:
        actions = await runtime_skill_hub.group_channel.run(
            SkillExecutionContext(session=session),
            mode="suggest_actions",
            session=session,
        )
        log_runtime(
            "npc_suggest_actions",
            session_id=session.session_id,
            event_id=session.current_event_id,
            actions=actions,
        )
        return actions

    async def seed_opening_messages(self, session: SessionState, context_text: str) -> List[GroupMessage]:
        trigger = f"事件 {session.current_event_name} 刚刚开始，关键人物已陆续抵达现场。"
        return await self.group_reply(session, trigger, context_text)

    def _eligible_proactive_dm_profiles(self, session: SessionState, trigger_message: str = "", turn_narration: str = "") -> List[NpcProfile]:
        if not self._has_proactive_dm_window(session):
            return []
        if not self._is_proactive_dm_moment(session, trigger_message, turn_narration):
            return []
        eligible: List[tuple[int, NpcProfile]] = []
        for profile in session.npc_profiles:
            memory = session.npc_memories.get(profile.name)
            if not memory or profile.availability != "active" or not profile.can_private_chat:
                continue
            if memory.suspicion >= 12:
                continue
            if memory.trust < self.PROACTIVE_DM_TRUST_THRESHOLD and memory.intimacy < self.PROACTIVE_DM_INTIMACY_THRESHOLD:
                continue
            dm_marker = f"proactive_dm:{session.node_index}"
            if dm_marker in memory.private_notes:
                continue
            score = int(memory.trust) * 2 + int(memory.intimacy) - int(memory.suspicion)
            eligible.append((score, profile))
        eligible.sort(key=lambda item: item[0], reverse=True)
        return [profile for _, profile in eligible]

    async def _generate_proactive_dm(self, session: SessionState, profile: NpcProfile, trigger_message: str, context_text: str) -> str:
        memory = session.npc_memories[profile.name]
        prompt_message = (
            f"你观察到玩家刚刚做了这件事：{trigger_message}\n"
            "请你主动给玩家发起一条私聊。"
        )
        reply = await runtime_skill_hub.npc_private_chat.run(
            SkillExecutionContext(session=session, message=prompt_message, context_text=context_text),
            profile=profile,
            memory=memory,
            session=session,
            message=prompt_message,
            context_text=context_text,
            base_prompt=self._profile_prompt(session, profile),
            proactive=True,
        )
        reply = (reply or "").strip()
        if not reply:
            return ""
        memory.recent_private_dialogues.extend([f"{profile.name} 主动私聊: {reply}"])
        memory.recent_private_dialogues = memory.recent_private_dialogues[-10:]
        memory.private_notes.append(f"proactive_dm:{session.node_index}")
        memory.private_notes.append(f"proactive_dm_turn:{session.turn_count}")
        memory.private_notes = memory.private_notes[-12:]
        memory.intimacy = _clamp(memory.intimacy + 1)
        memory.last_seen_status = profile.status
        memory.last_seen_node = session.node_index
        log_runtime(
            "npc_proactive_dm",
            session_id=session.session_id,
            event_id=session.current_event_id,
            npc_name=profile.name,
            trust=memory.trust,
            intimacy=memory.intimacy,
            suspicion=memory.suspicion,
            reply_chars=len(reply),
        )
        return f"[私聊] {profile.name}: {reply}"

    async def deliberate_after_action(
        self,
        session: SessionState,
        trigger_message: str,
        context_text: str = "",
        turn_narration: str = "",
    ) -> Tuple[List[GroupMessage], List[str], List[str]]:
        self._ensure_memories(session)
        participants = [item for item in session.npc_profiles if item.availability == "active"][: self.DELIBERATION_PARTICIPANT_LIMIT]
        if not participants:
            return [], [], []
        transcript_parts: List[str] = []
        group_entries: List[GroupMessage] = []
        dm_logs: List[str] = []
        updates: List[str] = []
        dm_candidate: tuple[int, NpcProfile, str] | None = None
        participant_names = [item.name for item in participants]
        log_runtime(
            "npc_deliberation_start",
            session_id=session.session_id,
            event_id=session.current_event_id,
            trigger=(trigger_message or "")[:160],
            participants=participant_names,
        )
        for profile in participants:
            memory = session.npc_memories[profile.name]
            result = await runtime_skill_hub.npc_deliberation.run(
                SkillExecutionContext(session=session, message=trigger_message, context_text=context_text),
                profile=profile,
                memory=memory,
                session=session,
                trigger_message=trigger_message,
                context_text=context_text,
                turn_narration=turn_narration,
                discussion_transcript="\n".join(transcript_parts[-6:]),
                participants=participant_names,
                base_prompt=self._profile_prompt(session, profile),
            )
            public_reply = str(result.get("public_reply", "") or "").strip()
            private_intent = bool(result.get("private_intent", False))
            private_reason = str(result.get("private_reason", "") or "").strip()
            note = str(result.get("note", "") or "").strip()
            memory.trust = _clamp(memory.trust + int(result.get("trust_delta", 0) or 0))
            memory.suspicion = _clamp(memory.suspicion + int(result.get("suspicion_delta", 0) or 0))
            memory.intimacy = _clamp(memory.intimacy + int(result.get("intimacy_delta", 0) or 0))
            memory.last_seen_status = profile.status
            memory.last_seen_node = session.node_index
            if public_reply:
                group_entries.append(GroupMessage(speaker=profile.name, content=public_reply))
                memory.recent_public_observations.append(public_reply)
                memory.recent_public_observations = memory.recent_public_observations[-10:]
                transcript_parts.append(f"{profile.name}: {public_reply}")
                updates.append(f"{profile.name} 在商议中表态：{public_reply[:30]}")
            if note:
                memory.private_notes.append(f"discussion:{session.node_index}:{note}")
                memory.private_notes = memory.private_notes[-12:]
                updates.append(f"{profile.name} 形成判断：{note[:24]}")
            if private_intent:
                score = int(memory.trust) * 2 + int(memory.intimacy) - int(memory.suspicion)
                if dm_candidate is None or score > dm_candidate[0]:
                    dm_candidate = (score, profile, private_reason or "我想和你私下谈谈。")
        if dm_candidate is not None:
            _, profile, private_reason = dm_candidate
            if self._has_proactive_dm_window(session) and self._is_proactive_dm_moment(session, trigger_message, turn_narration, private_reason):
                proactive_dm = await self._generate_proactive_dm(
                    session,
                    profile,
                    trigger_message=f"{trigger_message}\nNPC 内部讨论后的私下意图：{private_reason}",
                    context_text=context_text or turn_narration,
                )
                if proactive_dm:
                    dm_logs.append(proactive_dm)
        elif not group_entries:
            fallback_entries, fallback_dms = await self.maybe_push_messages(session, trigger_message, context_text, include_public=True)
            group_entries.extend(fallback_entries)
            dm_logs.extend(fallback_dms)
        log_runtime(
            "npc_deliberation_done",
            session_id=session.session_id,
            event_id=session.current_event_id,
            participant_count=len(participants),
            public_count=len(group_entries),
            dm_count=len(dm_logs),
        )
        return group_entries, dm_logs, updates

    async def maybe_push_messages(
        self,
        session: SessionState,
        trigger_message: str,
        context_text: str = "",
        include_public: bool = True,
    ) -> Tuple[List[GroupMessage], List[str]]:
        group_entries = await self.group_reply(session, trigger_message, context_text) if include_public else []
        dm_logs: List[str] = []
        candidates = self._eligible_proactive_dm_profiles(session, trigger_message, context_text)
        if candidates:
            proactive_dm = await self._generate_proactive_dm(session, candidates[0], trigger_message, context_text)
            if proactive_dm:
                dm_logs.append(proactive_dm)
        return group_entries, dm_logs

    async def advance_public_state(
        self,
        session: SessionState,
        player_action: str,
        turn_narration: str = "",
        director_notes: str = "",
        retrieved_context: str = "",
    ) -> List[str]:
        self._ensure_memories(session)
        updates: List[str] = []
        for profile in session.npc_profiles:
            memory = session.npc_memories[profile.name]
            prev_trust = int(memory.trust or 0)
            prev_suspicion = int(memory.suspicion or 0)
            prev_intimacy = int(memory.intimacy or 0)
            memory.recent_public_observations.append(player_action)
            memory.recent_public_observations = memory.recent_public_observations[-10:]
            memory.last_seen_status = profile.status
            memory.last_seen_node = session.node_index
            if "暴露" in player_action or "强攻" in player_action:
                memory.suspicion = _clamp(memory.suspicion + 4)
            if "合作" in player_action or "救" in player_action:
                memory.trust = _clamp(memory.trust + 3)
                memory.intimacy = _clamp(memory.intimacy + 2)
            trust_delta = int(memory.trust or 0) - prev_trust
            suspicion_delta = int(memory.suspicion or 0) - prev_suspicion
            intimacy_delta = int(memory.intimacy or 0) - prev_intimacy
            if suspicion_delta > 0:
                updates.append(f"{profile.name} 对你的戒备上升了。")
            elif trust_delta > 0 and intimacy_delta > 0:
                updates.append(f"{profile.name} 对你的观感明显转好。")
            elif trust_delta > 0:
                updates.append(f"{profile.name} 更愿意相信你了。")
            elif "交涉" in turn_narration or "试探" in turn_narration:
                updates.append(f"{profile.name} 仍在观察你的真实立场。")
            elif "战" in turn_narration or "杀" in turn_narration or "冲突" in turn_narration:
                updates.append(f"{profile.name} 被这次行动牵动，态度开始变化。")
        return updates


npc_agent = NpcAgent()
