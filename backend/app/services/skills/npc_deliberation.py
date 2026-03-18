from __future__ import annotations

from app.models.schemas import NpcMemoryState, NpcProfile, SessionState
from app.services.llm_client import llm_client
from app.services.skills.base import BaseAgentSkill, SkillExecutionContext
from app.services.skills.common import clamp, extract_json


class NpcDeliberationSkill(BaseAgentSkill):
    name = "npc_deliberation"
    description = "Let one NPC react to the player's latest action after seeing other NPC replies in sequence."

    def build_prompt(self, ctx: SkillExecutionContext, **kwargs) -> str:
        profile: NpcProfile = kwargs["profile"]
        memory: NpcMemoryState = kwargs["memory"]
        trigger_message = kwargs.get("trigger_message") or ctx.message
        context_text = kwargs.get("context_text") or ctx.context_text
        turn_narration = kwargs.get("turn_narration", "")
        transcript = kwargs.get("discussion_transcript", "")
        participants = kwargs.get("participants", [])
        base_prompt = kwargs.get("base_prompt", "")
        return (
            "你正在参加一次小说角色之间的短会商议。请只从当前角色视角发言，并输出严格 JSON。\n"
            f"当前角色：{profile.name}\n"
            f"身份：{profile.identity}\n"
            f"境界/序列：{profile.level}\n"
            f"当前状态：{profile.status}\n"
            f"性格：{profile.personality}\n"
            f"公开目标：{profile.public_goal}\n"
            f"隐藏点：{profile.secret}\n"
            f"记忆：trust={memory.trust}, suspicion={memory.suspicion}, intimacy={memory.intimacy}\n"
            f"当前事件：{ctx.session.current_event_name if ctx.session else ''}\n"
            f"参与讨论的 NPC：{', '.join(str(item) for item in participants if str(item).strip())}\n"
            f"玩家刚刚的行动：{trigger_message}\n"
            f"本轮叙事结果：{turn_narration}\n"
            f"此前讨论记录：{transcript or '暂无'}\n"
            f"原文与知识依据：{context_text}\n"
            "输出 JSON 对象，字段固定为：\n"
            "{"
            '"public_reply": string, '
            '"private_intent": boolean, '
            '"private_reason": string, '
            '"trust_delta": integer, '
            '"suspicion_delta": integer, '
            '"intimacy_delta": integer, '
            '"note": string'
            "}\n"
            "要求：\n"
            "1. public_reply 是当前 NPC 是否愿意公开说的一句话，不适合发言就返回空字符串。\n"
            "2. private_intent 表示该 NPC 是否想私下联系玩家。\n"
            "3. private_reason 用一句话说明为什么要私聊，若不私聊则留空。\n"
            "4. 三个 delta 只能给出 -3 到 3 的整数，表示这次讨论后该 NPC 对玩家关系的微调。\n"
            "5. note 用一句简短中文记录该 NPC 的私下判断，若没有则留空。\n"
            "6. 不要输出 JSON 之外的任何内容。\n"
            f"{base_prompt}"
        )

    def _fallback_payload(self, profile: NpcProfile, memory: NpcMemoryState) -> dict:
        public_reply = ""
        private_intent = False
        private_reason = ""
        trust_delta = 0
        suspicion_delta = 0
        intimacy_delta = 0
        note = ""
        if memory.trust >= max(4, memory.suspicion):
            public_reply = f"{profile.name}低声评价局势，表示还要继续观察玩家接下来的选择。"
        elif memory.suspicion >= 6:
            public_reply = f"{profile.name}神情警惕，提醒众人先别完全相信玩家的表态。"
            suspicion_delta = 1
        if memory.trust >= 8 or memory.intimacy >= 6:
            private_intent = True
            private_reason = "我想私下确认他的真实打算。"
        return {
            "public_reply": public_reply,
            "private_intent": private_intent,
            "private_reason": private_reason,
            "trust_delta": trust_delta,
            "suspicion_delta": suspicion_delta,
            "intimacy_delta": intimacy_delta,
            "note": note,
        }

    async def deliberate(
        self,
        *,
        profile: NpcProfile,
        memory: NpcMemoryState,
        session: SessionState,
        trigger_message: str,
        context_text: str,
        turn_narration: str,
        discussion_transcript: str,
        participants: list[str],
        base_prompt: str,
    ) -> dict:
        fallback_payload = self._fallback_payload(profile, memory)
        prompt = self.build_prompt(
            SkillExecutionContext(session=session, message=trigger_message, context_text=context_text),
            profile=profile,
            memory=memory,
            trigger_message=trigger_message,
            context_text=context_text,
            turn_narration=turn_narration,
            discussion_transcript=discussion_transcript,
            participants=participants,
            base_prompt=base_prompt,
        )
        raw = await llm_client.generate(
            prompt,
            fallback="",
            max_output_tokens=260,
            temperature=0.72,
            top_p=0.9,
        )
        data = extract_json(raw)
        if not isinstance(data, dict):
            return fallback_payload
        return {
            "public_reply": str(data.get("public_reply", "") or "").strip(),
            "private_intent": bool(data.get("private_intent", False)),
            "private_reason": str(data.get("private_reason", "") or "").strip(),
            "trust_delta": clamp(int(data.get("trust_delta", 0) or 0), -3, 3),
            "suspicion_delta": clamp(int(data.get("suspicion_delta", 0) or 0), -3, 3),
            "intimacy_delta": clamp(int(data.get("intimacy_delta", 0) or 0), -3, 3),
            "note": str(data.get("note", "") or "").strip(),
        }

    async def run(self, ctx: SkillExecutionContext, **kwargs):
        return await self.deliberate(
            profile=kwargs["profile"],
            memory=kwargs["memory"],
            session=kwargs.get("session") or ctx.session,
            trigger_message=kwargs.get("trigger_message") or ctx.message,
            context_text=kwargs.get("context_text") or ctx.context_text,
            turn_narration=kwargs.get("turn_narration", ""),
            discussion_transcript=kwargs.get("discussion_transcript", ""),
            participants=list(kwargs.get("participants", [])),
            base_prompt=kwargs.get("base_prompt", ""),
        )
