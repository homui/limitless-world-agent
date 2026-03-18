from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from app.models.schemas import (
    EndResponse,
    HistoryNovellaResponse,
    HistoryRunDetailResponse,
    HistoryStatusResponse,
    RewardSummary,
    RunHistoryEntry,
)
from app.services.llm_client import llm_client
from app.services.memory_service import memory_service

from .common import BOOK_DIR, HISTORY_FILE, clean_game_text, dedupe, now


class HistoryMixin:
    def _history_payload(self, payload: Dict[str, Any] | None = None) -> Dict[str, Any]:
        source = payload or {}
        total_runs = int(source.get("total_runs", 0) or 0)
        records = [item for item in source.get("records", []) if isinstance(item, dict)]
        return {"total_runs": max(total_runs, len(records)), "records": records}

    def _load_history(self) -> Dict[str, Any]:
        if not HISTORY_FILE.exists():
            return self._history_payload()
        try:
            raw = json.loads(HISTORY_FILE.read_text(encoding="utf-8-sig"))
        except Exception:
            return self._history_payload()
        return self._history_payload(raw)

    def _save_history(self, payload_or_total: Dict[str, Any] | int) -> None:
        if isinstance(payload_or_total, dict):
            payload = self._history_payload(payload_or_total)
        else:
            payload = self._load_history()
            payload["total_runs"] = max(0, int(payload_or_total))
        HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
        HISTORY_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def _grade_run(self, session) -> tuple[str, str]:
        main_score = int(session.quests.main_progress or 0)
        hidden_score = int(session.quests.hidden_progress or 0)
        if session.run_mode == "fixed":
            if session.outcome == "good":
                return "S", "完美通关"
            if session.outcome == "neutral":
                return "A", "完成主线"
            if hidden_score >= 40:
                return "B", "完成部分支线"
            return "C", "提前结束"
        if main_score >= 100 and hidden_score >= 50 and session.player.alive:
            return "S", "完美通关"
        if main_score >= 100 or session.outcome == "success":
            return "A", "完成主线"
        if hidden_score >= 40:
            return "B", "完成部分支线"
        return "C", "提前结束"

    def _reward_summary(self, session, event) -> RewardSummary:
        main_score = max(0, int(session.quests.main_progress or 0))
        hidden_score = max(0, int(session.quests.hidden_progress or 0))
        survival_bonus = 20 if session.player.alive else 0
        pace_bonus = max(0, 18 - int(session.turn_count or 0))
        points = main_score + hidden_score + survival_bonus + pace_bonus
        unlocked: List[str] = []
        if event.reward_hints:
            unlocked.extend(event.reward_hints[:2])
        if main_score >= 100:
            unlocked.append("主线通关奖励")
        if hidden_score >= 40:
            unlocked.append("支线情报奖励")
        if session.player.alive:
            unlocked.append("生还奖励")
        achievements: List[str] = []
        if session.player.alive and main_score >= 100:
            achievements.append("活着完成主线")
        if hidden_score >= 50:
            achievements.append("挖出隐藏信息")
        if int(session.turn_count or 0) <= int(session.ideal_end_turn or 0):
            achievements.append("高效通关")
        grade, grade_label = self._grade_run(session)
        return RewardSummary(
            points=points,
            unlocked=dedupe(unlocked)[:4],
            achievements=dedupe(achievements)[:4],
            grade=grade,
            grade_label=grade_label,
        )

    def _settlement_summary(self, session, event) -> str:
        rewards = self._reward_summary(session, event)
        outcome_map = {
            "good": "好结局",
            "neutral": "中性结局",
            "bad": "坏结局",
            "success": "主线完成",
            "dead": "角色死亡",
            "failed": "任务失败",
            "settled": "提前结算",
        }
        outcome_label = outcome_map.get(session.outcome or "", "本局结束")
        return (
            f"{outcome_label}。主线推进 {int(session.quests.main_progress or 0)}，"
            f"隐藏推进 {int(session.quests.hidden_progress or 0)}，"
            f"评级 {rewards.grade}（{rewards.grade_label}），奖励点数 {rewards.points}。"
        )

    def _build_history_entry(self, session, event) -> RunHistoryEntry:
        rewards = self._reward_summary(session, event)
        reward_parts = [f"{session.run_mode == 'fixed' and '固定模式' or '自由模式'}"]
        reward_parts.append(self._settlement_summary(session, event))
        if rewards.unlocked:
            reward_parts.append("解锁：" + "、".join(rewards.unlocked[:3]))
        return RunHistoryEntry(
            session_id=session.session_id,
            novel_id=session.novel_id,
            title=self.knowledge_index.novels.get(session.novel_id).title if self.knowledge_index.novels.get(session.novel_id) else session.novel_id,
            event_name=session.current_event_name or event.name,
            run_mode=session.run_mode,
            run_mode_label="固定模式" if session.run_mode == "fixed" else "自由模式",
            outcome=session.outcome or "",
            outcome_label=self._settlement_summary(session, event),
            grade=rewards.grade,
            grade_label=rewards.grade_label,
            turn_count=int(session.turn_count or 0),
            main_progress=int(session.quests.main_progress or 0),
            hidden_progress=int(session.quests.hidden_progress or 0),
            summary=clean_game_text(session.settlement_brief) or self._settlement_summary(session, event),
            settlement_brief=clean_game_text(session.settlement_brief) or self._settlement_summary(session, event),
            rewards_text=" / ".join(reward_parts),
            story_pages=[clean_game_text(item) for item in (session.story_updates or []) if clean_game_text(item)],
            story_page_summaries=[clean_game_text(item) for item in (session.story_summaries or []) if clean_game_text(item)],
            group_messages=[f"{item.speaker}: {item.content}" for item in (session.group_messages or []) if (item.speaker or item.content)],
            dm_history=[clean_game_text(item) for item in (session.dm_history or []) if clean_game_text(item)],
            novella_text="",
            ended_at=session.updated_at or now(),
        )

    def _append_history_record(self, session) -> None:
        if not session.ended:
            return
        knowledge = self.knowledge_index.novels.get(session.novel_id)
        if knowledge is None:
            return
        event = self._current_event(session, knowledge)
        payload = self._load_history()
        records = [item for item in payload.get("records", []) if isinstance(item, dict)]
        record = self._build_history_entry(session, event).model_dump(mode="json")
        replaced = False
        for index, item in enumerate(records):
            if item.get("session_id") == session.session_id:
                records[index] = record
                replaced = True
                break
        if not replaced:
            records.insert(0, record)
            payload["total_runs"] = int(payload.get("total_runs", 0) or 0) + 1
        payload["records"] = records[:20]
        payload["total_runs"] = max(int(payload.get("total_runs", 0) or 0), len(payload["records"]))
        self._save_history(payload)

    def history_status(self) -> HistoryStatusResponse:
        history = self._load_history()
        latest_session_id = ""
        if self.sessions:
            latest = max(self.sessions.values(), key=lambda item: item.updated_at or "")
            latest_session_id = latest.session_id
        recent_runs = [RunHistoryEntry.model_validate(item) for item in history.get("records", [])[:8]]
        return HistoryStatusResponse(
            has_history=bool(self.sessions) or bool(recent_runs),
            total_runs=max(int(history.get("total_runs", 0) or 0), len(recent_runs)),
            latest_session_id=latest_session_id,
            recent_runs=recent_runs,
        )

    def history_run_detail(self, session_id: str) -> HistoryRunDetailResponse:
        payload = self._load_history()
        for item in payload.get("records", []):
            if isinstance(item, dict) and item.get("session_id") == session_id:
                return HistoryRunDetailResponse(entry=RunHistoryEntry.model_validate(item))
        raise KeyError(session_id)

    async def history_run_novella(self, session_id: str) -> HistoryNovellaResponse:
        payload = self._load_history()
        records = [item for item in payload.get("records", []) if isinstance(item, dict)]
        index = next((i for i, item in enumerate(records) if item.get("session_id") == session_id), -1)
        if index < 0:
            raise KeyError(session_id)
        entry = RunHistoryEntry.model_validate(records[index])
        if entry.novella_text:
            return HistoryNovellaResponse(session_id=session_id, novella_text=entry.novella_text)
        fallback = "\n\n".join(
            part
            for part in [entry.summary, *entry.story_pages[:6], *entry.group_messages[:8], *entry.dm_history[:8]]
            if str(part or "").strip()
        ).strip() or "这是一段尚未整理成短篇小说的冒险经历。"
        if llm_client.is_ready():
            prompt = (
                f"把下面这段游戏经历改写成一篇 600 到 1200 字的短篇小说。\n"
                f"世界：{entry.title}\n"
                f"事件：{entry.event_name}\n"
                f"模式：{entry.run_mode_label}\n"
                f"结局：{entry.outcome_label}\n"
                "要求：保留人物关系和关键行动，不要出现程序字段。\n\n"
                f"{fallback}"
            )
            novella_text = (await llm_client.generate(prompt, fallback=fallback, max_output_tokens=1200, timeout_seconds=45)).strip() or fallback
        else:
            novella_text = fallback
        updated = entry.model_copy(update={"novella_text": novella_text})
        records[index] = updated.model_dump(mode="json")
        payload["records"] = records
        self._save_history(payload)
        return HistoryNovellaResponse(session_id=session_id, novella_text=novella_text)

    def reset_all(self) -> None:
        self.sessions.clear()
        self._save_sessions()
        self._save_history({"total_runs": 0, "records": []})
        memory_service.reset_all()

    def end_current_run(self, session_id: str) -> EndResponse:
        session = self.get_session(session_id)
        knowledge = self.knowledge_index.novels[session.novel_id]
        event = self._current_event(session, knowledge)
        if not session.ended:
            session.ended = True
            session.outcome = session.outcome or "settled"
            session.settlement_brief = self._settlement_summary(session, event)
            session.situation_brief = session.settlement_brief
            session.next_step_brief = "本局已结束，返回主神空间即可查看总结。"
            session.deadline_brief = "当前世界已结算。"
            session.story_updates.append(session.settlement_brief)
            session.story_summaries.append(self._trim(session.settlement_brief, 140))
            self._persist_session(session)
        self._append_history_record(session)
        rewards = self._reward_summary(session, event)
        return EndResponse(session=session, summary=session.settlement_brief, rewards=rewards)

    def _source_text_for_novel(self, knowledge: NovelKnowledge) -> str:
        source_path = (knowledge.source.source_path or "").strip()
        if source_path:
            path = Path(source_path)
            if not path.exists() and "backend" in path.parts and "book" in path.parts:
                try:
                    book_index = path.parts.index("book")
                except ValueError:
                    book_index = -1
                if book_index >= 0:
                    migrated = BOOK_DIR.joinpath(*path.parts[book_index + 1 :])
                    if migrated.exists():
                        path = migrated
            if not path.is_absolute():
                path = (BOOK_DIR / path).resolve()
            if path.exists():
                for encoding in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
                    try:
                        return path.read_text(encoding=encoding)
                    except Exception:
                        continue
        fallback = BOOK_DIR / f"{knowledge.title}.txt"
        if fallback.exists():
            for encoding in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
                try:
                    return fallback.read_text(encoding=encoding)
                except Exception:
                    continue
        return ""

    def _chapter_text_by_slice(self, knowledge: Any, chapter_id: str) -> tuple[str, str]:
        text = self._source_text_for_novel(knowledge)
        chapters = sorted(list(knowledge.condensed.chapters or []), key=lambda item: int(getattr(item, "order", 0) or 0))
        chapter = next((item for item in chapters if item.chapter_id == chapter_id), None)
        if chapter is None:
            return "", ""
        title = (chapter.title or chapter.chapter_id or "").strip()
        if text and int(chapter.end_offset or 0) > int(chapter.start_offset or 0):
            start = max(0, int(chapter.start_offset or 0))
            end = min(len(text), int(chapter.end_offset or 0))
            if end > start:
                return title, text[start:end].strip()
        related_chunks = [item for item in knowledge.condensed.chunk_summaries if chapter_id in (item.chapter_ids or [])]
        if related_chunks:
            merged = "\n\n".join((item.raw_text_excerpt or item.summary or "").strip() for item in related_chunks if (item.raw_text_excerpt or item.summary or "").strip())
            return title, merged.strip()
        return title, ""

    def novel_chapter_index(self, novel_id: str) -> Dict[str, Any]:
        knowledge = self.knowledge_index.novels.get(novel_id)
        if knowledge is None:
            raise KeyError("novel not found")
        chapters = sorted(list(knowledge.condensed.chapters or []), key=lambda item: int(getattr(item, "order", 0) or 0))
        items = [
            {
                "chapter_id": item.chapter_id,
                "title": item.title or item.chapter_id,
                "order": int(item.order or 0),
                "preview": self._trim(item.text_preview or "", 120),
            }
            for item in chapters
        ]
        if not items:
            items = [{"chapter_id": "chapter-1", "title": "第一章", "order": 1, "preview": ""}]
        return {"novel_id": novel_id, "title": knowledge.title, "total_chapters": len(items), "chapters": items}

    def novel_chapter_page(
        self,
        novel_id: str,
        chapter_id: str,
        *,
        page: int = 1,
        page_size: int = 1600,
    ) -> Dict[str, Any]:
        knowledge = self.knowledge_index.novels.get(novel_id)
        if knowledge is None:
            raise KeyError("novel not found")
        index_payload = self.novel_chapter_index(novel_id)
        title, text = self._chapter_text_by_slice(knowledge, chapter_id)
        safe_page_size = max(400, min(4000, int(page_size or 1600)))
        if not text:
            text = ""
        total_pages = max(1, (len(text) + safe_page_size - 1) // safe_page_size) if text else 1
        current_page = max(1, min(int(page or 1), total_pages))
        start = (current_page - 1) * safe_page_size
        end = start + safe_page_size
        content = text[start:end] if text else ""
        chapter_ids = [item["chapter_id"] for item in index_payload["chapters"]]
        chapter_pos = chapter_ids.index(chapter_id) if chapter_id in chapter_ids else 0
        return {
            "novel_id": novel_id,
            "title": knowledge.title,
            "chapter_id": chapter_id,
            "chapter_title": title or chapter_id,
            "page": current_page,
            "page_size": safe_page_size,
            "total_pages": total_pages,
            "content": content,
            "has_prev_page": current_page > 1,
            "has_next_page": current_page < total_pages,
            "prev_chapter_id": chapter_ids[chapter_pos - 1] if chapter_pos > 0 else "",
            "next_chapter_id": chapter_ids[chapter_pos + 1] if chapter_pos + 1 < len(chapter_ids) else "",
        }
