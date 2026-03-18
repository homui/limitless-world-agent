from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List

from app.models.schemas import AgentChoice, EventTemplate, NovelKnowledge, PlayerState, QuestState, SessionState
from app.runtime_logs import log_runtime
from app.services.llm_client import llm_client
from app.services.rag import SimpleRAG
from app.services.skills import SkillExecutionContext, runtime_skill_hub

JSON_BLOCK = re.compile(r"\{[\s\S]*\}")


def _extract_json(text: str) -> Dict[str, Any] | None:
    text = (text or '').strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except Exception:
        pass
    match = JSON_BLOCK.search(text)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except Exception:
        return None


@dataclass
class TurnResult:
    choice: AgentChoice
    narration: str
    main_delta: int
    hidden_delta: int
    accepted: bool
    rejection_reason: str
    suggestions: List[str]
    director_notes: str = ""


class AgentRuntime:
    def _fallback_choice(self, action: str) -> AgentChoice:
        text = action.lower()
        if any(word in text for word in ['调查', '搜索', '观察', '询问']):
            return AgentChoice(intent='investigate', risk=20, reason='fallback-investigate')
        if any(word in text for word in ['交谈', '私聊', '说服', '交流']):
            return AgentChoice(intent='talk', risk=15, reason='fallback-talk')
        if any(word in text for word in ['攻击', '战斗', '强攻']):
            return AgentChoice(intent='fight', risk=65, reason='fallback-fight')
        if any(word in text for word in ['撤退', '离开', '逃走']):
            return AgentChoice(intent='retreat', risk=10, reason='fallback-retreat')
        return AgentChoice(intent='investigate', risk=25, reason='fallback-default')

    def _apply_deltas(self, player: PlayerState, quests: QuestState, deltas: Dict[str, int]) -> None:
        quests.main_progress = max(0, min(100, quests.main_progress + deltas['main_delta']))
        quests.hidden_progress = max(0, min(100, quests.hidden_progress + deltas['hidden_delta']))

    async def _rule_agent(self, action: str, session: SessionState, context_text: str) -> Dict[str, Any] | None:
        prompt = (
            f"当前事件：{session.current_event_name}\n"
            f"玩家状态：{session.player.identity} / {session.player.level} / HP {session.player.hp} / Energy {session.player.energy}\n"
            f"背景：{session.background_brief}\n"
            f"建议动作：{' | '.join(session.suggested_actions[:4])}\n"
            f"原文与知识依据：{context_text}\n"
            f"玩家动作：{action}\n"
            "判断该动作是否合理，并只返回 JSON："
            '{"accepted":true,"intent":"talk|investigate|fight|use_item|retreat|invalid","risk":0,"reason":"","rejection_reason":"","suggestions":["..."]}'
        )
        raw = await llm_client.generate(prompt, fallback='')
        return _extract_json(raw)

    async def _director_agent(self, action: str, session: SessionState, choice: AgentChoice, context_text: str) -> Dict[str, Any] | None:
        prompt = (
            f"当前事件：{session.current_event_name}\n"
            f"玩家动作：{action}\n"
            f"意图：{choice.intent} / 风险：{choice.risk}\n"
            f"原文与知识依据：{context_text}\n"
            "请只返回 JSON，决定这一轮的数值变化："
            '{"main_delta":10,"hidden_delta":4,"scene_shift":""}'
        )
        raw = await llm_client.generate(prompt, fallback='')
        return _extract_json(raw)

    async def _narrator_agent(self, action: str, session: SessionState, choice: AgentChoice, deltas: Dict[str, int], context_text: str) -> str:
        fallback = f"你选择了{action}。局势因此出现新的变化，事件“{session.current_event_name}”继续向前推进。"
        prompt = (
            f"当前事件：{session.current_event_name}\n"
            f"动作：{action}\n"
            f"意图：{choice.intent}\n"
            f"数值变化：{json.dumps(deltas, ensure_ascii=False)}\n"
            f"原文与知识依据：{context_text}\n"
            "请用符合原著风格的叙事方式写 180 到 320 字的推进文本，不要分点。"
        )
        text = await llm_client.generate(prompt, fallback=fallback)
        return text.strip() or fallback

    async def _resolve_context_snippets(self, action: str, session: SessionState, context_snippets: List[str] | None, *, knowledge: NovelKnowledge | None, rag: SimpleRAG | None, current_event: EventTemplate | None) -> List[str]:
        if knowledge is None or rag is None or current_event is None:
            return list(context_snippets or [])
        retrieval = await runtime_skill_hub.event_retrieval.run(
            SkillExecutionContext(session=session, knowledge=knowledge, rag=rag, event=current_event, query=f"{session.current_event_name} {session.current_location} {action}"),
            knowledge=knowledge,
            rag=rag,
            session=session,
            event=current_event,
            query=f"{session.current_event_name} {session.current_location} {action}",
            top_k=3,
            usable_for='action_validation',
            layer='event',
            node_id=session.current_node_id,
        )
        return retrieval.get('contexts', []) or list(context_snippets or [])

    async def resolve_turn(self, action: str, session: SessionState, context_snippets: List[str] | None = None, *, knowledge: NovelKnowledge | None = None, rag: SimpleRAG | None = None, current_event: EventTemplate | None = None) -> TurnResult:
        contexts = await self._resolve_context_snippets(action, session, context_snippets, knowledge=knowledge, rag=rag, current_event=current_event)
        context_text = '\n'.join(contexts)
        fallback_suggestions = session.suggested_actions[:3] or ['调查当前事件核心线索。', '与关键人物交流，确认其立场。', '避免在公开场合暴露真实底牌。']

        rule_payload = await self._rule_agent(action, session, context_text) if llm_client.is_ready() else None
        choice = self._fallback_choice(action)
        accepted = True
        rejection_reason = ''
        suggestions = fallback_suggestions
        if rule_payload:
            intent = str(rule_payload.get('intent', choice.intent)).strip().lower()
            if intent not in {'talk', 'investigate', 'fight', 'use_item', 'retreat', 'invalid'}:
                intent = choice.intent
            risk = max(0, min(100, int(rule_payload.get('risk', choice.risk))))
            choice = AgentChoice(intent=intent, risk=risk, reason=str(rule_payload.get('reason', 'llm-rule'))[:160])
            accepted = bool(rule_payload.get('accepted', True)) and intent != 'invalid'
            rejection_reason = str(rule_payload.get('rejection_reason', '该动作与当前剧情不符。'))[:160]
            suggestions = [str(item).strip() for item in rule_payload.get('suggestions', []) if str(item).strip()][:3] or fallback_suggestions
        if not accepted:
            return TurnResult(choice=choice, narration='', main_delta=0, hidden_delta=0, accepted=False, rejection_reason=rejection_reason, suggestions=suggestions)

        director_payload = await self._director_agent(action, session, choice, context_text) if llm_client.is_ready() else None
        deltas = {'main_delta': 10, 'hidden_delta': 4}
        if director_payload:
            for key, lower, upper in (('main_delta', 0, 60), ('hidden_delta', 0, 40)):
                try:
                    value = int(director_payload.get(key, deltas[key]))
                except Exception:
                    value = deltas[key]
                deltas[key] = max(lower, min(upper, value))
        self._apply_deltas(session.player, session.quests, deltas)
        narration = await self._narrator_agent(action, session, choice, deltas, context_text) if llm_client.is_ready() else f"你选择了{action}，局势发生变化。"
        director_notes = str(director_payload.get('scene_shift', ''))[:160] if director_payload else 'fallback-director'
        return TurnResult(choice=choice, narration=narration, main_delta=deltas['main_delta'], hidden_delta=deltas['hidden_delta'], accepted=True, rejection_reason='', suggestions=suggestions, director_notes=director_notes)


agent_runtime = AgentRuntime()


_original_resolve_turn = AgentRuntime.resolve_turn


async def _resolve_turn_logged(
    self: AgentRuntime,
    action: str,
    session: SessionState,
    context_snippets: List[str] | None = None,
    *,
    knowledge: NovelKnowledge | None = None,
    rag: SimpleRAG | None = None,
    current_event: EventTemplate | None = None,
) -> TurnResult:
    log_runtime(
        "turn_start",
        session_id=session.session_id,
        event_id=getattr(current_event, "event_id", ""),
        action=(action or "")[:120],
        initial_context_count=len(context_snippets or []),
    )
    result = await _original_resolve_turn(
        self,
        action,
        session,
        context_snippets,
        knowledge=knowledge,
        rag=rag,
        current_event=current_event,
    )
    log_runtime(
        "turn_done",
        session_id=session.session_id,
        event_id=getattr(current_event, "event_id", ""),
        accepted=result.accepted,
        intent=result.choice.intent,
        risk=result.choice.risk,
        narration_chars=len(result.narration or ""),
        suggestions=result.suggestions,
    )
    return result


AgentRuntime.resolve_turn = _resolve_turn_logged


async def _narrator_agent_v2(
    self: AgentRuntime,
    action: str,
    session: SessionState,
    choice: AgentChoice,
    deltas: Dict[str, int],
    context_text: str,
) -> str:
    fallback = f"你选择了{action}。局势因此出现新的变化，事件“{session.current_event_name}”继续向前推进。"
    complexity = len(context_text or "") + len(session.background_brief or "") + len(session.current_event_summary or "")
    if session.run_mode == "free":
        if complexity >= 2600:
            target_range = "260 到 420"
        elif complexity >= 1600:
            target_range = "220 到 340"
        else:
            target_range = "180 到 280"
        max_output_tokens = 360
    else:
        if complexity >= 2600:
            target_range = "420 到 700"
        elif complexity >= 1600:
            target_range = "320 到 560"
        else:
            target_range = "240 到 420"
        max_output_tokens = 520
    prompt = (
        f"当前事件：{session.current_event_name}\n"
        f"当前目标：{session.mission_brief}\n"
        f"背景摘要：{session.background_brief}\n"
        f"动作：{action}\n"
        f"意图：{choice.intent}\n"
        f"数值变化：{json.dumps(deltas, ensure_ascii=False)}\n"
        f"原文与知识依据：{context_text}\n"
        f"请用符合原著风格的叙事方式写 {target_range} 字的剧情推进文本。"
        "必须交代这次行动造成了什么影响、局势怎样变化、人物作何反应，以及下一步风险。不要分点，不要照抄原文。"
    )
    text = await llm_client.generate(
        prompt,
        fallback=fallback,
        max_output_tokens=max_output_tokens,
        temperature=0.9,
        top_p=0.92,
    )
    return text.strip() or fallback


AgentRuntime._narrator_agent = _narrator_agent_v2


def _impossible_action_gate_v2(self: AgentRuntime, action: str, session: SessionState, context_text: str) -> tuple[bool, str]:
    text = (action or "").strip()
    merged = f"{text}\n{context_text}\n{session.background_brief}\n{session.power_brief}"
    hard_impossible_patterns = [
        ("瞬移", "当前没有足够依据支持你瞬间移动到远处地点。"),
        ("直接传送", "当前没有足够依据支持你直接传送到目标地点。"),
        ("时间倒流", "当前剧情和已知能力不足以支持时间倒流。"),
        ("回到过去", "当前剧情和已知能力不足以支持回到过去。"),
        ("起死回生", "当前剧情和已知能力不足以直接让死者复活。"),
        ("复活死人", "当前剧情和已知能力不足以直接让死者复活。"),
    ]
    for needle, reason in hard_impossible_patterns:
        if needle in text:
            return False, reason

    remote_markers = ["千里之外", "万里之外", "另一座城", "另一座城市", "另一个大陆", "另一个世界"]
    if any(marker in text for marker in remote_markers) and any(word in text for word in ["立刻到", "马上到", "瞬间到", "直接到", "出现在"]):
        return False, "当前行动试图在没有足够依据的前提下立刻跨越过远距离。"

    overreach_words = ["一击秒杀", "抬手镇杀", "瞬间杀死", "当场秒杀"]
    if any(word in text for word in overreach_words):
        power_text = f"{session.player.level} {session.power_brief} {merged}"
        if not any(keyword in power_text for keyword in ["顶尖", "巅峰", "序列0", "序列1", "化神", "渡劫", "帝", "圣王", "天尊"]):
            return False, "以你当前已知实力，直接宣称瞬间秒杀强敌缺乏足够依据。"

    return True, ""


async def _rule_agent_v2(self: AgentRuntime, action: str, session: SessionState, context_text: str) -> Dict[str, Any] | None:
    prompt = (
        f"当前事件：{session.current_event_name}\n"
        f"玩家状态：{session.player.identity} / {session.player.level} / HP {session.player.hp} / Energy {session.player.energy}\n"
        f"背景：{session.background_brief}\n"
        f"原文与知识依据：{context_text}\n"
        f"玩家动作：{action}\n"
        "你是规则裁定 Agent。你的职责只有一个：判断这个动作在当前世界设定下是否明显不可能发生。\n"
        "不要因为动作偏离主线、违背当前建议、可能激怒角色、可能让剧情走歪、可能造成严重后果，就拒绝动作。\n"
        "只在以下情况 accepted=false：\n"
        "1. 明显超出当前角色已知能力或资源上限，例如低境界直接秒杀高阶强者。\n"
        "2. 明显违反空间距离，例如没有依据却瞬移到很远的地点。\n"
        "3. 明显违反当前世界规则，例如无依据地时间倒流、让死人复活。\n"
        "除此之外一律 accepted=true，把风险和后果交给后续导演处理。\n"
        "请只返回 JSON："
        '{"accepted":true,"intent":"talk|investigate|fight|use_item|retreat|invalid","risk":0,"reason":"","rejection_reason":"","suggestions":["..."]}'
    )
    raw = await llm_client.generate(prompt, fallback="")
    return _extract_json(raw)


def _stable_action_offset(action: str, session: SessionState) -> int:
    seed = f"{session.current_event_id}:{session.turn_count}:{action or ''}"
    return (sum(ord(ch) for ch in seed) % 3) - 1


def _time_weighted_progress_deltas(
    session: SessionState,
    choice: AgentChoice,
    action: str,
    director_payload: Dict[str, Any] | None,
) -> Dict[str, int]:
    next_turn = int(session.turn_count or 0) + 1
    soft_turn = max(1, int(session.soft_climax_turn or 5))
    ideal_turn = max(soft_turn, int(session.ideal_end_turn or 7))
    deadline_turn = max(ideal_turn, int(session.deadline_turn or 10))
    current_main = int(session.quests.main_progress or 0)
    current_hidden = int(session.quests.hidden_progress or 0)

    base_main_by_intent = {
        "investigate": 4,
        "talk": 3,
        "fight": 5,
        "use_item": 4,
        "retreat": 2,
    }
    base_hidden_by_intent = {
        "investigate": 3,
        "talk": 4,
        "fight": 2,
        "use_item": 3,
        "retreat": 1,
    }
    main_delta = base_main_by_intent.get(choice.intent, 3)
    hidden_delta = base_hidden_by_intent.get(choice.intent, 2)

    if next_turn < soft_turn:
        hidden_delta += 1
    elif next_turn >= ideal_turn:
        main_delta += 2
    else:
        main_delta += 1

    if current_main < 35 and next_turn >= soft_turn:
        main_delta += 1
    if current_hidden < 25 and choice.intent in {"investigate", "talk", "use_item"}:
        hidden_delta += 1

    if choice.risk >= 65:
        main_delta += 1
    elif choice.risk <= 15:
        main_delta = max(1, main_delta - 1)

    if next_turn >= deadline_turn - 1:
        main_delta += 1

    offset = _stable_action_offset(action, session)
    if choice.intent in {"investigate", "talk"}:
        hidden_delta += offset
    else:
        main_delta += offset

    suggested_main = None
    suggested_hidden = None
    if director_payload:
        try:
            suggested_main = int(director_payload.get("main_delta", 0))
        except Exception:
            suggested_main = None
        try:
            suggested_hidden = int(director_payload.get("hidden_delta", 0))
        except Exception:
            suggested_hidden = None

    if suggested_main is not None and suggested_main > 0:
        main_delta = round((main_delta * 0.6) + (suggested_main * 0.4))
    if suggested_hidden is not None and suggested_hidden > 0:
        hidden_delta = round((hidden_delta * 0.6) + (suggested_hidden * 0.4))

    if current_main >= 85:
        main_delta = min(main_delta, 5)
    if current_hidden >= 85:
        hidden_delta = min(hidden_delta, 4)

    return {
        "hp_delta": 0,
        "energy_delta": -4 if choice.intent != "retreat" else -2,
        "main_delta": max(1, min(12, int(main_delta))),
        "hidden_delta": max(0, min(8, int(hidden_delta))),
    }


async def _resolve_turn_v2(
    self: AgentRuntime,
    action: str,
    session: SessionState,
    context_snippets: List[str] | None = None,
    *,
    knowledge: NovelKnowledge | None = None,
    rag: SimpleRAG | None = None,
    current_event: EventTemplate | None = None,
) -> TurnResult:
    log_runtime(
        "turn_start",
        session_id=session.session_id,
        event_id=getattr(current_event, "event_id", ""),
        action=(action or "")[:120],
        initial_context_count=len(context_snippets or []),
    )
    contexts = await self._resolve_context_snippets(action, session, context_snippets, knowledge=knowledge, rag=rag, current_event=current_event)
    context_text = "\n".join(contexts)
    fallback_suggestions = session.suggested_actions[:3] or ["调查当前事件核心线索。", "与关键人物交流，确认其立场。", "先行动，再根据反馈调整策略。"]

    impossible_ok, impossible_reason = self._impossible_action_gate(action, session, context_text)
    choice = self._fallback_choice(action)
    suggestions = fallback_suggestions

    rule_payload = await self._rule_agent(action, session, context_text) if llm_client.is_ready() else None
    if rule_payload:
        intent = str(rule_payload.get("intent", choice.intent)).strip().lower()
        if intent not in {"talk", "investigate", "fight", "use_item", "retreat", "invalid"}:
            intent = choice.intent
        risk = max(0, min(100, int(rule_payload.get("risk", choice.risk))))
        choice = AgentChoice(intent=intent, risk=risk, reason=str(rule_payload.get("reason", "llm-rule"))[:160])
        suggestions = [str(item).strip() for item in rule_payload.get("suggestions", []) if str(item).strip()][:3] or fallback_suggestions
        llm_rejection = bool(rule_payload.get("accepted", True)) is False or intent == "invalid"
        if llm_rejection and not impossible_ok:
            impossible_reason = str(rule_payload.get("rejection_reason", impossible_reason or "当前动作在设定上明显不可能发生。"))[:160]

    if not impossible_ok:
        result = TurnResult(
            choice=choice,
            narration="",
            main_delta=0,
            hidden_delta=0,
            accepted=False,
            rejection_reason=impossible_reason,
            suggestions=suggestions,
        )
        log_runtime(
            "turn_done",
            session_id=session.session_id,
            event_id=getattr(current_event, "event_id", ""),
            accepted=result.accepted,
            intent=result.choice.intent,
            risk=result.choice.risk,
            narration_chars=0,
            suggestions=result.suggestions,
        )
        return result

    director_payload = await self._director_agent(action, session, choice, context_text) if llm_client.is_ready() else None
    deltas = _time_weighted_progress_deltas(session, choice, action, director_payload)
    narration = await self._narrator_agent(action, session, choice, deltas, context_text) if llm_client.is_ready() else f"你选择了{action}，局势发生了变化。"
    director_notes = str(director_payload.get("scene_shift", ""))[:160] if director_payload else "fallback-director"
    result = TurnResult(
        choice=choice,
        narration=narration,
        main_delta=deltas["main_delta"],
        hidden_delta=deltas["hidden_delta"],
        accepted=True,
        rejection_reason="",
        suggestions=suggestions,
        director_notes=director_notes,
    )
    log_runtime(
        "turn_done",
        session_id=session.session_id,
        event_id=getattr(current_event, "event_id", ""),
        accepted=result.accepted,
        intent=result.choice.intent,
        risk=result.choice.risk,
        narration_chars=len(result.narration or ""),
        suggestions=result.suggestions,
    )
    return result


AgentRuntime._impossible_action_gate = _impossible_action_gate_v2
AgentRuntime._rule_agent = _rule_agent_v2
AgentRuntime.resolve_turn = _resolve_turn_v2
