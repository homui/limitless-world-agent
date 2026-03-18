from __future__ import annotations

import json

from app.models.schemas import NpcMemoryState, NpcProfile, SessionState
from app.services.llm_client import llm_client
from app.services.skills.base import BaseAgentSkill, SkillExecutionContext


def _extract_json_array(text: str) -> list[str] | None:
    text = (text or '').strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except Exception:
        return None
    if not isinstance(data, list):
        return None
    return [str(item).strip() for item in data if str(item).strip()]


class GroupChannelDecisionSkill(BaseAgentSkill):
    name = "group_channel_decision"
    description = "Decide NPC public-channel replies and suggested player actions from shared context."

    def build_prompt(self, ctx: SkillExecutionContext, **kwargs) -> str:
        profile: NpcProfile = kwargs["profile"]
        memory: NpcMemoryState = kwargs["memory"]
        trigger_message = kwargs.get("trigger_message") or ctx.message
        context_text = kwargs.get("context_text") or ctx.context_text
        base_prompt = kwargs.get("base_prompt", "")
        return (
            f"你正在扮演小说人物 {profile.name} 在公共频道中的发言。\n"
            f"身份：{profile.identity}\n"
            f"境界/序列：{profile.level}\n"
            f"当前状态：{profile.status}\n"
            f"性格：{profile.personality}\n"
            f"记忆：trust={memory.trust}, suspicion={memory.suspicion}, intimacy={memory.intimacy}\n"
            f"当前事件：{ctx.session.current_event_name if ctx.session else ''}\n"
            f"频道触发内容：{trigger_message}\n"
            f"原文与知识依据：{context_text}\n"
            "要求：\n"
            "1. 只在该角色合理会公开说话时发言。\n"
            "2. 回复控制在 40 到 120 字。\n"
            "3. 要符合角色立场，不泄露不该公开的信息。\n"
            f"{base_prompt}"
        )

    async def decide_reply(self, *, profile: NpcProfile, memory: NpcMemoryState, session: SessionState, trigger_message: str, context_text: str, base_prompt: str) -> str:
        prompt = self.build_prompt(
            SkillExecutionContext(session=session, message=trigger_message, context_text=context_text),
            profile=profile,
            memory=memory,
            trigger_message=trigger_message,
            context_text=context_text,
            base_prompt=base_prompt,
        )
        text = await llm_client.generate(
            prompt,
            fallback='',
            max_output_tokens=180,
            temperature=0.88,
            top_p=0.9,
        )
        return text.strip()

    async def suggest_actions(self, session: SessionState) -> list[str]:
        if not llm_client.is_ready():
            return []
        prompt = (
            f"基于当前事件 {session.current_event_name}、背景 {session.background_brief}、玩家状态 {session.player_brief}、最近剧情 {' '.join(session.story_updates[-4:])}，"
            "给出 3 条简洁、具体、可执行的下一步动作建议。只返回 JSON 数组。"
        )
        raw = await llm_client.generate(
            prompt,
            fallback='',
            max_output_tokens=220,
            temperature=0.72,
            top_p=0.88,
        )
        parsed = _extract_json_array(raw)
        return parsed[:3] if parsed else []

    async def run(self, ctx: SkillExecutionContext, **kwargs):
        if kwargs.get('mode') == 'suggest_actions':
            return await self.suggest_actions(kwargs['session'])
        return await self.decide_reply(
            profile=kwargs['profile'],
            memory=kwargs['memory'],
            session=kwargs.get('session') or ctx.session,
            trigger_message=kwargs.get('trigger_message') or ctx.message,
            context_text=kwargs.get('context_text') or ctx.context_text,
            base_prompt=kwargs.get('base_prompt', ''),
        )
