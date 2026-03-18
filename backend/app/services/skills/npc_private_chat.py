from __future__ import annotations

from app.models.schemas import NpcMemoryState, NpcProfile, SessionState
from app.services.llm_client import llm_client
from app.services.skills.base import BaseAgentSkill, SkillExecutionContext


PLAYER_ROLE_GUARD = (
    "玩家是被投入当前事件的新身份介入者，不是原著主角，"
    "也不会自动继承原著主角的人际关系、宿命、称呼或专属待遇。"
)


class NpcPrivateChatSkill(BaseAgentSkill):
    name = "npc_private_chat"
    description = "Generate private NPC replies using profile, memory, session state, and retrieved context."

    def build_prompt(self, ctx: SkillExecutionContext, **kwargs) -> str:
        profile: NpcProfile = kwargs["profile"]
        memory: NpcMemoryState = kwargs["memory"]
        message = kwargs.get("message") or ctx.message
        context_text = kwargs.get("context_text") or ctx.context_text
        base_prompt = kwargs.get("base_prompt", "")
        proactive = bool(kwargs.get("proactive"))
        message_label = "NPC 主动私聊意图" if proactive else "玩家私聊内容"
        extra_rule = (
            "4. 这是 NPC 主动发起的私聊，要自然说明为什么此时要私下联系玩家，并给出一点具体信息、试探、提醒或邀约。\n"
            if proactive
            else ""
        )
        length_rule = "5. 回复控制在 80 到 180 字。\n" if proactive else "4. 回复控制在 80 到 180 字。\n"
        player_summary = ""
        if ctx.session:
            player = ctx.session.player
            player_summary = f"玩家当前身份：{player.name} / {player.identity} / {player.level}\n玩家当前状态：{player.status_summary}\n"
        return (
            f"你正在扮演小说人物 {profile.name}。\n"
            f"身份：{profile.identity}\n"
            f"境界/序列：{profile.level}\n"
            f"当前状态：{profile.status}\n"
            f"性格：{profile.personality}\n"
            f"公开目标：{profile.public_goal}\n"
            f"隐藏点：{profile.secret}\n"
            f"记忆：trust={memory.trust}, suspicion={memory.suspicion}, intimacy={memory.intimacy}\n"
            f"当前事件：{ctx.session.current_event_name if ctx.session else ''}\n"
            f"{PLAYER_ROLE_GUARD}\n"
            f"{player_summary}"
            f"原文与知识依据：{context_text}\n"
            f"{message_label}：{message}\n"
            "要求：\n"
            "1. 回复必须符合该角色身份和当前剧情。\n"
            "2. 只说角色此时合理知道和愿意说的内容。\n"
            "3. 必须把玩家视为当前事件中的新介入者，不要默认把玩家当成原著主角。\n"
            "4. 如果没有在本局剧情、NPC记忆或玩家当前身份里明确建立关系，不要擅自把玩家当成师兄、旧识、恋人、宿命之人、继承人或任何原著专属关系对象。\n"
            "5. 对玩家的称呼优先使用“你”或基于当前身份的中性称呼，不要把玩家叫成其他原著角色的名字。\n"
            f"{extra_rule}"
            f"{length_rule}"
            f"{base_prompt}"
        )

    async def reply(
        self,
        *,
        profile: NpcProfile,
        memory: NpcMemoryState,
        session: SessionState,
        message: str,
        context_text: str,
        base_prompt: str,
        proactive: bool = False,
    ) -> str:
        fallback = (
            f"{profile.name}压低声音说：这件事不适合在明面上谈，你若愿意，之后找个僻静处，我再告诉你细节。"
            if proactive
            else f"{profile.name}沉默了片刻，没有直接回答，只是用审视的目光打量着你。"
        )
        prompt = self.build_prompt(
            SkillExecutionContext(session=session, message=message, context_text=context_text),
            profile=profile,
            memory=memory,
            message=message,
            context_text=context_text,
            base_prompt=base_prompt,
            proactive=proactive,
        )
        text = await llm_client.generate(
            prompt,
            fallback=fallback,
            max_output_tokens=320,
            temperature=0.95,
            top_p=0.92,
        )
        return text.strip() or fallback

    async def run(self, ctx: SkillExecutionContext, **kwargs):
        return await self.reply(
            profile=kwargs["profile"],
            memory=kwargs["memory"],
            session=kwargs.get("session") or ctx.session,
            message=kwargs.get("message") or ctx.message,
            context_text=kwargs.get("context_text") or ctx.context_text,
            base_prompt=kwargs.get("base_prompt", ""),
            proactive=bool(kwargs.get("proactive")),
        )
