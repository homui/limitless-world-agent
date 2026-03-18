from __future__ import annotations

import asyncio
import json
import random
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncIterator, Dict, Iterable, List

from app.models.schemas import (
    ChatResponse,
    EventTemplate,
    GameStartRequest,
    GodSpaceIntroResponse,
    GroupChatRequest,
    GroupChatResponse,
    GroupMessage,
    KnowledgeIndex,
    NovelCatalogItem,
    NovelKnowledge,
    PlayerState,
    SessionState,
)
from app.services.agent_runtime import agent_runtime
from app.services.knowledge_db import KnowledgeDb, export_knowledge_db, knowledge_db_path
from app.services.llm_client import llm_client
from app.services.memory_service import memory_service
from app.services.npc_agent import npc_agent
from app.services.preprocess import preprocess_novel_file_sync
from app.services.rag import SimpleRAG
from app.services.skills import runtime_skill_hub

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
BOOK_DIR = Path(__file__).resolve().parent.parent.parent.parent / "book"
ARTIFACT_DIR = DATA_DIR / "rebuild_artifacts"
SESSIONS_FILE = DATA_DIR / "sessions.json"
HISTORY_FILE = DATA_DIR / "player_history.json"

VALID_ROLES = ["协力者", "调查者", "旁观者", "潜入者", "执行者", "交易者"]
LOTM_ROLE_MAP = {
    "协力者": "事件协力者",
    "调查者": "调查者",
    "旁观者": "观察者",
    "潜入者": "潜行者",
    "执行者": "行动执行者",
    "交易者": "情报交易者",
}
SEQUENCE_RE = re.compile(r"序列\s*([0-9]+)")
CHINESE_NAME_RE = re.compile(r"^[\u4e00-\u9fff]{2,4}$")


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def ndjson(payload: Dict[str, Any]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")


def dedupe(items: Iterable[str]) -> List[str]:
    seen: set[str] = set()
    output: List[str] = []
    for item in items:
        value = (item or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        output.append(value)
    return output


def clean_game_text(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if "???" in text:
        return ""
    if re.search(r"[éåæ].{5,}", text):
        return ""
    return text


def normalize_run_mode(run_mode: str) -> str:
    return "fixed" if str(run_mode or "").strip().lower() == "fixed" else "free"


def strip_json_fence(text: str) -> str:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def parse_json_object(text: str) -> Dict[str, Any]:
    cleaned = strip_json_fence(text)
    if not cleaned:
        return {}
    try:
        data = json.loads(cleaned)
        return data if isinstance(data, dict) else {}
    except Exception:
        match = re.search(r"\{.*\}", cleaned, re.S)
        if not match:
            return {}
        try:
            data = json.loads(match.group(0))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


def sample_generation_params(kind: str) -> tuple[float, float]:
    ranges = {
        "story_frame": ((0.58, 0.82), (0.88, 0.96)),
        "opening_scene": ((0.82, 1.02), (0.90, 0.98)),
        "fixed_turn": ((0.76, 0.98), (0.90, 0.97)),
        "source_summary": ((0.38, 0.58), (0.84, 0.92)),
    }
    temp_range, top_p_range = ranges.get(kind, ((0.6, 0.85), (0.88, 0.96)))
    return round(random.uniform(*temp_range), 2), round(random.uniform(*top_p_range), 2)


def normalize_action_signature(text: str) -> str:
    return "".join(ch for ch in str(text or "").lower() if ch.isalnum())


class BaseGameService:
    def __init__(self) -> None:
        self.sessions: Dict[str, SessionState] = {}
        self.knowledge_index = self._load_knowledge()
        self.rags: Dict[str, SimpleRAG] = {
            novel_id: SimpleRAG(knowledge)
            for novel_id, knowledge in self.knowledge_index.novels.items()
        }
        self.knowledge_dbs: Dict[str, KnowledgeDb] = {}
        for novel_id in self.knowledge_index.novels:
            db_path = knowledge_db_path(novel_id)
            if db_path.exists():
                self.knowledge_dbs[novel_id] = KnowledgeDb(db_path)
        self._load_sessions()

    def _trim(self, text: str, limit: int = 160) -> str:
        clean = " ".join((text or "").split())
        return clean if len(clean) <= limit else clean[:limit].rstrip() + "..."

    def _artifact_knowledge_files(self) -> List[Path]:
        if not ARTIFACT_DIR.exists():
            return []
        return sorted(path for path in ARTIFACT_DIR.glob("*/knowledge.json") if path.is_file())

    def _load_knowledge(self) -> KnowledgeIndex:
        novels: Dict[str, NovelKnowledge] = {}
        for path in self._artifact_knowledge_files():
            try:
                raw = json.loads(path.read_text(encoding="utf-8-sig"))
                knowledge = NovelKnowledge(**raw)
            except Exception:
                continue
            novels[knowledge.novel_id] = knowledge
        if novels:
            return KnowledgeIndex(novels=novels)

        default_book = next((path for path in sorted(BOOK_DIR.glob("*.txt")) if path.is_file()), None)
        if default_book is not None:
            knowledge = preprocess_novel_file_sync(
                novel_id=default_book.stem,
                title=default_book.stem,
                book_path=str(default_book),
                target_words=18000,
            )
            return KnowledgeIndex(novels={knowledge.novel_id: knowledge})
        return KnowledgeIndex(novels={})

    def preload_knowledge(self, knowledge: NovelKnowledge) -> None:
        self.knowledge_index.novels[knowledge.novel_id] = knowledge
        self.rags[knowledge.novel_id] = SimpleRAG(knowledge)
        db_path = export_knowledge_db(knowledge)
        self.knowledge_dbs[knowledge.novel_id] = KnowledgeDb(db_path)

    def delete_knowledge(self, novel_id: str) -> None:
        if novel_id not in self.knowledge_index.novels:
            raise KeyError("knowledge not found")
        self.knowledge_index.novels.pop(novel_id, None)
        self.rags.pop(novel_id, None)
        self.sessions = {
            session_id: session
            for session_id, session in self.sessions.items()
            if session.novel_id != novel_id
        }
        db = self.knowledge_dbs.pop(novel_id, None)
        if db is not None:
            db.delete()
        artifact_dir = ARTIFACT_DIR / novel_id
        if artifact_dir.exists():
            shutil.rmtree(artifact_dir, ignore_errors=True)
        self._save_sessions()

    def _load_sessions(self) -> None:
        if not SESSIONS_FILE.exists():
            return
        try:
            raw = json.loads(SESSIONS_FILE.read_text(encoding="utf-8-sig"))
        except Exception:
            return
        for session_id, payload in raw.get("sessions", {}).items():
            try:
                self.sessions[session_id] = SessionState(**payload)
            except Exception:
                continue

    def _save_sessions(self) -> None:
        SESSIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "sessions": {
                session_id: session.model_dump(mode="json")
                for session_id, session in self.sessions.items()
            }
        }
        SESSIONS_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def _persist_session(self, session: SessionState) -> None:
        session.updated_at = now()
        self.sessions[session.session_id] = session
        self._save_sessions()
        memory_service.write_session_snapshot(session)

    def shutdown(self) -> None:
        try:
            self._save_sessions()
        except Exception:
            pass

    def _infer_power_system_label(self, knowledge: NovelKnowledge) -> str:
        ps = knowledge.power_system
        if ps.system_name:
            return ps.system_name
        if ps.realm_order:
            return " / ".join(ps.realm_order[:4])
        if ps.paths:
            path_names = [path.name for path in ps.paths[:3] if path.name]
            if path_names:
                return " | ".join(path_names)
        if ps.realms:
            return " / ".join(realm.name for realm in ps.realms[:4] if realm.name)
        return "未知力量体系"

    def _infer_tone(self, knowledge: NovelKnowledge) -> str:
        world = knowledge.world
        candidates = [world.tone, world.genre, world.narrative_drive]
        candidates.extend(world.themes[:2])
        clean = dedupe(candidates)
        return " / ".join(clean[:3]) if clean else "风格待整理"

    def _catalog_item(self, knowledge: NovelKnowledge) -> NovelCatalogItem:
        return NovelCatalogItem(
            novel_id=knowledge.novel_id,
            title=knowledge.title,
            summary=self._trim(knowledge.world.story_overview or knowledge.condensed.synopsis or knowledge.world.setting),
            setting=self._trim(knowledge.world.setting or knowledge.world.history_overview, 240),
            genre=knowledge.world.genre,
            era=knowledge.world.era,
            tone=self._infer_tone(knowledge),
            power_system=self._infer_power_system_label(knowledge),
            event_count=len(knowledge.event_templates),
            playable_node_count=len(knowledge.game_nodes),
            character_count=len(knowledge.characters),
            core_conflicts=dedupe(knowledge.world.core_conflicts)[:4],
            key_figures=dedupe([card.name for card in knowledge.characters[:8]]),
        )

    def god_space_intro(self) -> GodSpaceIntroResponse:
        novels = [self._catalog_item(item) for item in self.knowledge_index.novels.values()]
        novels.sort(key=lambda item: (item.playable_node_count, item.event_count, item.character_count), reverse=True)
        return GodSpaceIntroResponse(
            intro_pages=[
                "主神空间会把你投放进某部小说的重要事件。你不会替代原著主角，而是以贴合背景的新身份切入局势。",
                "进入前你可以查看世界详情、章节原文和历史经历。进入后系统会根据事件背景生成任务、人物关系和可行动方向。",
                "自由模式更开放，固定模式会把事件压缩成数轮关键决策。无论哪种模式，目标都是在不脱离世界观的前提下推进事件。",
            ],
            available_novels=novels,
        )

    def get_session(self, session_id: str) -> SessionState:
        if session_id not in self.sessions:
            raise KeyError("session not found")
        return self.sessions[session_id]

    def _choose_world(self, novel_id: str | None = None) -> NovelKnowledge:
        if novel_id:
            knowledge = self.knowledge_index.novels.get(novel_id)
            if knowledge is None:
                raise ValueError(f"novel not found: {novel_id}")
            return knowledge
        novels = list(self.knowledge_index.novels.values())
        if not novels:
            raise ValueError("no knowledge available")
        weights = [
            max(1, len(item.game_nodes) * 3 + len(item.event_templates) * 2 + len(item.characters))
            for item in novels
        ]
        return random.choices(novels, weights=weights, k=1)[0]

    def _canonical_stage(self, stage: str) -> str:
        text = (stage or "").lower()
        if "early" in text:
            return "early"
        if "late" in text:
            return "late"
        return "mid"

    def _is_lotm_world(self, knowledge: NovelKnowledge) -> bool:
        joined = " ".join(
            [
                knowledge.title,
                knowledge.world.setting,
                knowledge.power_system.system_name,
                " ".join(knowledge.power_system.realm_order),
                " ".join(path.name for path in knowledge.power_system.paths),
            ]
        )
        return "诡秘" in joined or "序列" in joined or "塔罗会" in joined

    def _lotm_default_level_for_stage(self, stage: str) -> str:
        canonical = self._canonical_stage(stage)
        if canonical == "early":
            return "序列9"
        if canonical == "late":
            return "序列7"
        return "序列8"

    def _lotm_identity_for_role(self, role: str, faction: str) -> str:
        mapped = LOTM_ROLE_MAP.get(role, role)
        return f"{faction} / {mapped}" if faction else mapped

    def _realm_rank_lookup(self, knowledge: NovelKnowledge) -> tuple[Dict[str, int], List[str]]:
        order = [item for item in knowledge.power_system.realm_order if item]
        rank_map = {name: index for index, name in enumerate(order)}
        return rank_map, order

    def _normalize_level(self, knowledge: NovelKnowledge, level: str) -> str:
        value = (level or "").strip()
        if not value:
            return ""
        if self._is_lotm_world(knowledge):
            match = SEQUENCE_RE.search(value)
            if match:
                return f"序列{match.group(1)}"
            return value if "序列" in value else self._lotm_default_level_for_stage("mid")
        rank_map, ordered = self._realm_rank_lookup(knowledge)
        if value in rank_map:
            return value
        for name in ordered:
            if name in value or value in name:
                return name
        return value

    def _related_event_characters(self, knowledge: NovelKnowledge, event: EventTemplate) -> List[Any]:
        lookup = {card.name: card for card in knowledge.characters}
        for card in knowledge.characters:
            for alias in card.aliases:
                lookup.setdefault(alias, card)
        output: List[Any] = []
        for name in dedupe(list(event.involved_characters) + list(event.spawn_npcs)):
            card = lookup.get(name)
            if card and card not in output:
                output.append(card)
        return output

    def _context_term_hits(self, values: Iterable[str], context_text: str) -> List[str]:
        text = context_text or ""
        return dedupe([value for value in values if value and value in text])

    def _reserved_player_names(self, knowledge: NovelKnowledge) -> set[str]:
        return {
            str(value or "").strip().lower()
            for card in knowledge.characters
            for value in [card.name, *card.aliases]
            if str(value or "").strip()
        }

    async def _generate_safe_player_name(self, knowledge: NovelKnowledge, event: EventTemplate, role: str, faction: str) -> str:
        reserved_names = self._reserved_player_names(knowledge)
        if self._is_lotm_world(knowledge):
            fallback_pool = ["伊恩", "维尔", "莫娜", "艾琳", "海柔尔", "西蒙"]
        else:
            fallback_pool = ["林舟", "沈临", "顾渊", "苏遥", "陆青", "许宁", "程越", "楚宁"]
        fallback = next((item for item in fallback_pool if item.lower() not in reserved_names), fallback_pool[0])
        if not llm_client.is_ready():
            return fallback
        forbidden_examples = "、".join(sorted(reserved_names)[:18])
        prompt = (
            f"为小说《{knowledge.title}》当前事件生成一个符合背景的玩家姓名。\n"
            f"事件：{event.name}\n"
            f"角色定位：{role}\n"
            f"倾向阵营：{faction or '无'}\n"
            "要求：\n"
            "1. 只输出一个姓名，不要解释。\n"
            "2. 这个姓名必须是小说中不存在的新人物姓名。\n"
            "3. 不得复用任何已有角色名、别名，尤其不能使用原著主角姓名。\n"
            "4. 姓名要符合小说背景和语言风格。\n"
            f"禁止复用的已有姓名示例：{forbidden_examples or '无'}"
        )
        for _ in range(3):
            raw_name = (await llm_client.generate(prompt, fallback=fallback, max_output_tokens=32)).strip()
            candidate = re.split(r"[\s，,。；;：:]+", raw_name, maxsplit=1)[0].strip()
            if candidate and candidate.lower() not in reserved_names:
                return candidate
        return fallback

    async def _generate_player_name(self, knowledge: NovelKnowledge, event: EventTemplate, role: str, faction: str) -> str:
        if self._is_lotm_world(knowledge):
            fallback = random.choice(["伊恩", "维尔", "莫娜", "艾琳", "海柔尔", "西蒙"])
        else:
            samples = [card.name for card in knowledge.characters if CHINESE_NAME_RE.fullmatch(card.name or "")]
            fallback = random.choice(samples) if samples else random.choice(["林舟", "沈临", "顾渊", "苏遥", "陆青", "许宁"])
        if not llm_client.is_ready():
            return fallback
        prompt = (
            f"为小说《{knowledge.title}》当前事件生成一个符合背景的玩家名字。\n"
            f"事件：{event.name}\n"
            f"角色定位：{role}\n"
            f"倾向阵营：{faction or '无'}\n"
            "只输出一个名字，不要解释。"
        )
        name = (await llm_client.generate(prompt, fallback=fallback, max_output_tokens=32)).strip()
        return name or fallback

    def _pick_precise_level(self, knowledge: NovelKnowledge, event: EventTemplate) -> str:
        related = self._related_event_characters(knowledge, event)
        level_candidates = [event.recommended_power]
        level_candidates.extend(card.level for card in related if card.level)
        return runtime_skill_hub.power_system.judge_level(
            knowledge,
            event,
            level_candidates=level_candidates,
            normalize_level=self._normalize_level,
            related_characters=related,
            realm_rank_lookup=self._realm_rank_lookup,
            is_lotm_world=self._is_lotm_world,
            lotm_default_level_for_stage=self._lotm_default_level_for_stage,
            canonical_stage=self._canonical_stage,
        )

    async def _pick_player_profile(self, knowledge: NovelKnowledge, event: EventTemplate) -> PlayerState:
        player = await runtime_skill_hub.player_identity.generate(
            knowledge,
            event,
            name_generator=self._generate_safe_player_name,
            level_picker=self._pick_precise_level,
            equipment_picker=self._pick_equipment,
            is_lotm_world=self._is_lotm_world,
            lotm_identity_for_role=self._lotm_identity_for_role,
            valid_roles=VALID_ROLES,
        )
        reserved_names = {
            str(value or "").strip().lower()
            for card in knowledge.characters
            for value in [card.name, *card.aliases]
            if str(value or "").strip()
        }
        if str(player.name or "").strip().lower() in reserved_names:
            fallback_pool = ["林舟", "沈临", "顾渊", "苏遥", "陆青", "许宁"]
            if self._is_lotm_world(knowledge):
                fallback_pool = ["伊恩", "维尔", "莫娜", "艾琳", "海柔尔", "西蒙"]
            safe_name = next((item for item in fallback_pool if item.lower() not in reserved_names), fallback_pool[0])
            player = player.model_copy(update={"name": safe_name})
        return player

    def _current_event(self, session: SessionState, knowledge: NovelKnowledge) -> EventTemplate:
        if session.current_event_id:
            for event in knowledge.event_templates:
                if event.event_id == session.current_event_id:
                    return event
        for event in knowledge.event_templates:
            if event.name == session.current_event_name:
                return event
        return EventTemplate(
            event_id=session.current_event_id or f"{knowledge.novel_id}-session-event",
            name=session.current_event_name or "关键事件",
            stage=session.current_event_stage or "mid",
            summary=session.current_event_summary,
            related_locations=[session.current_location] if session.current_location else [],
            source_chunk_ids=[block.chunk_id for block in session.event_source_blocks],
        )

    async def chat_with_npc(self, session_id: str, npc_name: str, message: str) -> ChatResponse:
        session = self.get_session(session_id)
        knowledge = self.knowledge_index.novels[session.novel_id]
        event = self._current_event(session, knowledge)
        profile = next((item for item in session.npc_profiles if item.name == npc_name), None)
        if profile is None:
            raise KeyError("npc not found")
        if not profile.can_private_chat or profile.availability != "active":
            reply = f"{npc_name} 当前不方便私聊。"
        else:
            contexts = self._retrieval_context(
                session,
                knowledge,
                event,
                query=f"{npc_name} {message}",
                usable_for="npc_private",
                layer="character",
                npc_name=npc_name,
            )
            reply = await npc_agent.private_reply(session, npc_name, message, "\n".join(contexts))
        dm_entry = f"[私聊] 你 -> {npc_name}: {message}"
        session.dm_history.append(dm_entry)
        session.dm_history.append(f"[私聊] {npc_name}: {reply}")
        group_entries, dm_pushes = await npc_agent.maybe_push_messages(session, f"{npc_name} 私聊后状态变化", "")
        session.group_messages.extend(group_entries)
        session.dm_history.extend(dm_pushes)
        self._persist_session(session)
        return ChatResponse(
            npc_name=npc_name,
            reply=reply,
            dm_entry=dm_entry,
            group_entries=group_entries,
            dm_pushes=dm_pushes,
            session=session,
        )

    async def private_chat_stream(self, session_id: str, npc_name: str, message: str) -> AsyncIterator[bytes]:
        response = await self.chat_with_npc(session_id, npc_name, message)
        yield ndjson({"type": "dm-chunk", "reply": response.reply})
        yield ndjson({"type": "done", "session": response.session.model_dump(mode="json")})

    async def group_chat(self, req: GroupChatRequest) -> GroupChatResponse:
        session = self.get_session(req.session_id)
        player_entry = GroupMessage(speaker="玩家", content=req.message)
        session.group_messages.append(player_entry)
        knowledge = self.knowledge_index.novels[session.novel_id]
        event = self._current_event(session, knowledge)
        contexts = self._retrieval_context(
            session,
            knowledge,
            event,
            query=req.message,
            usable_for="npc_public",
            layer="event",
        )
        npc_entries = await npc_agent.group_reply(session, req.message, "\n".join(contexts))
        session.group_messages.extend(npc_entries)
        _, dm_entries = await npc_agent.maybe_push_messages(session, req.message, "\n".join(contexts), include_public=False)
        session.dm_history.extend(dm_entries)
        self._persist_session(session)
        return GroupChatResponse(
            player_entry=player_entry,
            npc_entries=npc_entries,
            dm_entries=dm_entries,
            session=session,
        )

    async def group_chat_stream(self, req: GroupChatRequest) -> AsyncIterator[bytes]:
        response = await self.group_chat(req)
        yield ndjson({"type": "done", "session": response.session.model_dump(mode="json")})
