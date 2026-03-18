from __future__ import annotations

from dataclasses import dataclass
from typing import List

from app.models.schemas import AgentChoice, PlayerState, QuestState, SessionState
from app.services.memory_service import memory_service


@dataclass
class AgentContextBundle:
    world_context: str
    story_context: str
    player_context: str
    npc_context: str
    chat_context: str
    memory_context: str
    retrieved_context: str


@dataclass
class AgentEngine:
    """Multi-agent prompt orchestration and deterministic fallback logic."""

    def build_context(self, session: SessionState, context_snippets: List[str]) -> AgentContextBundle:
        world_context = (
            f"世界背景：{session.background_brief}\n"
            f"当前事件：{session.current_event_name} / {session.current_event_summary}\n"
            f"当前地点：{session.current_location}"
        )
        story_context = "\n".join(session.story_updates[-5:])
        player_context = (
            f"玩家姓名：{session.player.name}\n"
            f"玩家身份：{session.player.identity}\n"
            f"当前状态：{session.player.status_summary}\n"
            f"等级/境界：{session.player.level}\n"
            f"主线/隐藏进度：{session.quests.main_progress}% / {session.quests.hidden_progress}%"
        )
        npc_lines = [
            f"{profile.name} | {profile.title} | {profile.level} | {profile.availability} | {profile.status} | 目标:{profile.public_goal}"
            for profile in session.npc_profiles
        ]
        npc_context = "\n".join(npc_lines[-8:])
        group_context = "\n".join(f"{message.speaker}: {message.content}" for message in session.group_messages[-8:])
        dm_context = "\n".join(session.dm_history[-8:])
        chat_context = f"群聊历史：\n{group_context}\n\n私聊历史：\n{dm_context}"
        memory_context = memory_service.read_session_snapshot(session.session_id) or memory_service.read_campaign_memory()
        retrieved_context = "\n\n".join(context_snippets[:3])
        return AgentContextBundle(
            world_context=world_context,
            story_context=story_context,
            player_context=player_context,
            npc_context=npc_context,
            chat_context=chat_context,
            memory_context=memory_context,
            retrieved_context=retrieved_context,
        )

    def build_rule_prompt(self, action: str, session: SessionState, context: AgentContextBundle) -> str:
        return (
            "你是规则裁定 Agent。你的职责是判断玩家行动是否符合当前小说背景、剧情阶段、人物实力与场景限制。\n"
            "请输出严格 JSON，不要解释。\n"
            "字段：accepted(boolean), intent, risk, reason, rejection_reason, suggestions(array of 3 strings), allowed_scope, likely_cost。\n"
            "intent 只能是：talk investigate fight use_item retreat invalid。\n"
            "判定标准：\n"
            "1. 不能让玩家做超出当前境界、资源或已知信息范围的事。\n"
            "2. 不能让玩家跳过关键剧情因果，不能突然知道不该知道的真相。\n"
            "3. 如果行动太模糊、太离谱、太跳脱，accepted=false。\n"
            "4. suggestions 要给出三个更合理、当前就能执行的动作。\n\n"
            f"玩家动作：{action}\n\n"
            f"{context.world_context}\n\n"
            f"最近剧情：\n{context.story_context}\n\n"
            f"玩家状态：\n{context.player_context}\n\n"
            f"当前相关 NPC：\n{context.npc_context}\n\n"
            f"历史与记忆：\n{context.chat_context}\n\n{context.memory_context}\n\n"
            f"检索到的原著上下文：\n{context.retrieved_context}\n"
        )

    def build_director_prompt(self, action: str, session: SessionState, choice: AgentChoice, context: AgentContextBundle) -> str:
        return (
            "你是剧情导演 Agent。你的职责是根据已被规则允许的动作，决定这一回合对局势造成的实际影响。\n"
            "请输出严格 JSON，不要解释。\n"
            "字段：main_delta, hidden_delta, scene_shift, npc_pressure, reveal_level。\n"
            "约束：\n"
            "1. 数值变化必须克制且可信，不能一次把主线推满。\n"
            "2. talk/investigate 更偏信息收益；fight 更偏风险与推进；retreat 更偏保命但推进较少。\n"
            "3. 需要考虑当前在线 NPC、群聊和近期剧情对局势的放大作用。\n\n"
            f"玩家动作：{action}\n"
            f"意图与风险：intent={choice.intent}, risk={choice.risk}, reason={choice.reason}\n\n"
            f"{context.world_context}\n\n"
            f"最近剧情：\n{context.story_context}\n\n"
            f"玩家状态：\n{context.player_context}\n\n"
            f"NPC 状态：\n{context.npc_context}\n\n"
            f"聊天与记忆：\n{context.chat_context}\n\n{context.memory_context}\n\n"
            f"原著上下文：\n{context.retrieved_context}\n"
        )

    def build_narrator_prompt(self, action: str, session: SessionState, choice: AgentChoice, deltas: dict, context: AgentContextBundle) -> str:
        return (
            "你是叙事 Agent。你的职责是把已经裁定好的结果写成小说式的回合正文。\n"
            "要求：\n"
            "1. 使用第二人称。\n"
            "2. 写 220 到 420 字。\n"
            "3. 必须体现环境、人物反应、信息变化和风险感。\n"
            "4. 不要分点，不要总结，不要跳出当前场景。\n"
            "5. 文字要贴近原著相关片段的文风、节奏和措辞密度，但不要直接照抄原文句子。\n\n"
            f"玩家动作：{action}\n"
            f"意图与风险：intent={choice.intent}, risk={choice.risk}\n"
            f"数值后果：{deltas}\n\n"
            f"{context.world_context}\n\n"
            f"最近剧情：\n{context.story_context}\n\n"
            f"当前活跃 NPC：\n{context.npc_context}\n\n"
            f"原著上下文与文风参考：\n{context.retrieved_context}\n"
        )

    def choose_action(self, action: str, player: PlayerState) -> AgentChoice:
        lowered = action.lower()
        if any(k in lowered for k in ("talk", "speak", "ask", "沟通", "对话", "交涉", "试探", "套话")):
            return AgentChoice(intent="talk", risk=20, reason="social interaction")
        if any(k in lowered for k in ("investigate", "search", "调查", "侦查", "追踪", "观察", "搜集")):
            return AgentChoice(intent="investigate", risk=35, reason="active investigation")
        if any(k in lowered for k in ("fight", "attack", "战斗", "出手", "击杀", "强攻")):
            base = 75 if player.power_tier == "mid-high" else 90
            return AgentChoice(intent="fight", risk=base, reason="direct confrontation")
        if any(k in lowered for k in ("use", "item", "道具", "法宝", "资源", "技能")):
            return AgentChoice(intent="use_item", risk=30, reason="resource usage")
        if any(k in lowered for k in ("retreat", "run", "撤退", "逃跑", "规避")):
            return AgentChoice(intent="retreat", risk=25, reason="risk avoidance")
        return AgentChoice(intent="invalid", risk=10, reason="unclear action")

    def apply_choice(self, choice: AgentChoice, player: PlayerState, quests: QuestState) -> str:
        if choice.intent == "talk":
            quests.hidden_progress = min(100, quests.hidden_progress + 15)
            return "你通过对话获得了关键关系线索，隐藏任务推进。"
        if choice.intent == "investigate":
            quests.main_progress = min(100, quests.main_progress + 20)
            return "你调查到了事件核心证据，主线任务推进。"
        if choice.intent == "fight":
            quests.main_progress = min(100, quests.main_progress + 25)
            return "你在高风险战斗中取胜，但也付出了明显代价。"
        if choice.intent == "use_item":
            quests.main_progress = min(100, quests.main_progress + 10)
            quests.hidden_progress = min(100, quests.hidden_progress + 10)
            return "你合理使用了手头资源，局势发生偏转。"
        if choice.intent == "retreat":
            quests.main_progress = min(100, quests.main_progress + 5)
            return "你选择保全自己并重整节奏，暂时规避致命风险。"
        return "你的行动意图不够清晰，只获得了有限进展。"


agent_engine = AgentEngine()
