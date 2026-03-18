from __future__ import annotations

import asyncio
import json
import re
import threading
import weakref
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures.thread import _worker, _threads_queues
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, List, Sequence

from app.log_paths import PREPROCESS_LOG_FILE as PREPROCESS_LOG
from app.models.schemas import (
    ChapterSlice,
    CharacterCard,
    CharacterRelation,
    ChunkKnowledgeSummary,
    CondensedArtifact,
    EventTemplate,
    EventPhase,
    FactionCard,
    GameNode,
    LocationCard,
    NovelKnowledge,
    PowerPathSpec,
    PowerSystemSpec,
    RagChunk,
    RealmLevel,
    SourceMetadata,
    TimelineEvent,
    WorldSpec,
)
from app.services.llm_client import llm_client
from app.services.model_config import model_config_service

READ_ENCODINGS = ("utf-8", "utf-8-sig", "gb18030", "gbk")
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_\u4e00-\u9fff]+")
CHAPTER_HEADER_PATTERN = re.compile(
    r"(?m)^(?P<title>(?:正文\s*)?(?:第\s*[0-9零一二三四五六七八九十百千万两〇○]+\s*[章节卷回部篇幕集]\s*.*|Chapter\s+\d+.*|CHAPTER\s+\d+.*|卷\s*[0-9零一二三四五六七八九十百千万两〇○]+.*))$"
)
JSON_BLOCK_PATTERN = re.compile(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", re.S)
DEFAULT_CHAPTERS_PER_CHUNK = 8
DEFAULT_MAX_CHARS_PER_CHUNK = 18000
DEFAULT_TARGET_WORDS = 30000
DEFAULT_SUMMARY_WORKERS = 2
ProgressCallback = Callable[[dict[str, Any]], None]
ChunkPersistCallback = Callable[[ChunkKnowledgeSummary], None]

class DaemonThreadPoolExecutor(ThreadPoolExecutor):
    def _adjust_thread_count(self) -> None:
        if self._idle_semaphore.acquire(timeout=0):
            return

        def weakref_cb(_, q=self._work_queue):
            q.put(None)

        num_threads = len(self._threads)
        if num_threads < self._max_workers:
            thread_name = "%s_%d" % (self._thread_name_prefix or self, num_threads)
            thread = threading.Thread(
                name=thread_name,
                target=_worker,
                args=(
                    weakref.ref(self, weakref_cb),
                    self._work_queue,
                    self._initializer,
                    self._initargs,
                ),
            )
            thread.daemon = True
            thread.start()
            self._threads.add(thread)
            _threads_queues[thread] = self._work_queue

@dataclass
class RawChapter:
    chapter_id: str
    title: str
    order: int
    text: str
    start_offset: int
    end_offset: int

@dataclass
class ChunkBundle:
    chunk_id: str
    order: int
    title: str
    chapter_ids: List[str]
    chapter_range: str
    chapter_titles: List[str]
    text: str
    source_start_offset: int
    source_end_offset: int

CHUNK_SUMMARY_FALLBACK = {
    "summary": "该分块总结生成失败，请人工补充。",
    "story_progress": "剧情推进信息缺失。",
    "world_facts": [],
    "history_facts": [],
    "power_facts": [],
    "faction_facts": [],
    "location_facts": [],
    "character_facts": [],
    "key_events": [],
    "public_facts": [],
    "hidden_facts": [],
    "active_characters": [],
    "present_factions": [],
    "present_locations": [],
    "visible_items": [],
    "abilities_used": [],
    "public_channel_hooks": [],
    "private_channel_hooks": [],
    "source_type": "narrative",
    "visibility": "mixed",
    "usable_for": ["opening", "npc_public", "npc_private", "action_validation"],
    "style_notes": [],
    "tags": [],
}


def _normalize_visibility(value: Any) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return "mixed"
    mapping = {
        "public": "public",
        "mixed": "mixed",
        "secret": "secret",
        "公开": "public",
        "公共": "public",
        "公有": "public",
        "半公开": "mixed",
        "混合": "mixed",
        "部分公开": "mixed",
        "private": "secret",
        "hidden": "secret",
        "confidential": "secret",
        "secretive": "secret",
        "秘密": "secret",
        "隐秘": "secret",
        "隐藏": "secret",
        "私密": "secret",
    }
    return mapping.get(text, "mixed")

FINAL_KNOWLEDGE_FALLBACK = {
    "world": {
        "setting": "",
        "tone": "",
        "core_conflicts": [],
        "core_rules": [],
        "taboos": [],
        "history_overview": "",
        "story_overview": "",
        "themes": [],
    },
    "power_system": {
        "system_name": "",
        "overview": "",
        "realms": [],
        "advancement_signals": [],
        "common_weapons": [],
        "special_resources": [],
        "risk_notes": [],
        "system_rules": [],
    },
    "timeline": [],
    "characters": [],
    "factions": [],
    "locations": [],
    "event_templates": [],
    "game_nodes": [],
    "salient_terms": [],
    "synopsis": "",
    "background_digest": "",
    "narrative_digest": "",
}

WORLD_SYNTHESIS_FALLBACK = {
    "world": {
        "setting": "",
        "tone": "",
        "genre": "",
        "era": "",
        "narrative_drive": "",
        "naming_style": "",
        "core_conflicts": [],
        "core_rules": [],
        "taboos": [],
        "history_overview": "",
        "story_overview": "",
        "themes": [],
    }
}

POWER_SYNTHESIS_FALLBACK = {
    "power_system": {
        "system_name": "",
        "overview": "",
        "realms": [],
        "realm_order": [],
        "realm_aliases": {},
        "advancement_signals": [],
        "common_weapons": [],
        "special_resources": [],
        "resource_types": [],
        "allowed_common_weapons_by_realm": {},
        "risk_notes": [],
        "system_rules": [],
        "cross_world_adapter": [],
    }
}

def read_text_with_fallback(path: str | Path) -> str:
    target = Path(path)
    last_error: UnicodeDecodeError | None = None
    for encoding in READ_ENCODINGS:
        try:
            return target.read_text(encoding=encoding)
        except UnicodeDecodeError as exc:
            last_error = exc
    if last_error is not None:
        raise last_error
    return target.read_text(encoding="utf-8")

def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\r", " ").replace("\n", " ")).strip()

def _shorten(text: str, limit: int = 200) -> str:
    cleaned = _normalize_text(text)
    return cleaned if len(cleaned) <= limit else cleaned[:limit].rstrip() + "…"

def _excerpt_from_source_text(text: str, start: int, end: int, limit: int = 500) -> str:
    if not text:
        return ""
    start = max(0, int(start or 0))
    end = max(start, int(end or 0))
    snippet = text[start:end] if end > start else text[start : start + limit * 2]
    return _shorten(snippet, limit) if snippet else ""

def _ensure_chunk_raw_excerpts(
    chunk_summaries: Sequence[ChunkKnowledgeSummary],
    *,
    source_path: str = "",
    original_text: str = "",
    limit: int = 500,
) -> str:
    source_text = original_text or ""
    needs_source = any((not item.raw_text_excerpt) and (item.source_end_offset > item.source_start_offset) for item in chunk_summaries)
    if not source_text and needs_source and source_path:
        try:
            source_text = read_text_with_fallback(Path(source_path))
        except Exception:
            source_text = ""
    if not source_text:
        return source_text
    for item in chunk_summaries:
        if item.raw_text_excerpt:
            continue
        item.raw_text_excerpt = _excerpt_from_source_text(
            source_text,
            item.source_start_offset,
            item.source_end_offset,
            limit=limit,
        )
    return source_text

def _token_count(text: str) -> int:
    return len(TOKEN_PATTERN.findall(text))

def _safe_list(value: Any, limit: int | None = None) -> List[str]:
    if not isinstance(value, list):
        return []
    result: List[str] = []
    seen: set[str] = set()
    for item in value:
        text = _normalize_text(str(item))
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
        if limit is not None and len(result) >= limit:
            break
    return result

def _safe_str(value: Any, limit: int = 400) -> str:
    return _shorten(str(value or ""), limit)

def _clip_text(text: str, limit: int) -> str:
    normalized = text.strip()
    if len(normalized) <= limit:
        return normalized
    head = max(1200, int(limit * 0.75))
    tail = max(600, limit - head - 80)
    return normalized[:head].rstrip() + "\n\n[...中间章节内容已按模型输出预算省略...]\n\n" + normalized[-tail:].lstrip()

def _summary_length_instruction() -> tuple[str, int]:
    char_budget = model_config_service.summary_char_budget()
    lower = max(220, int(char_budget * 0.55))
    upper = max(lower + 80, int(char_budget * 0.85))
    return f"{lower}-{upper}字", upper

def _adaptive_chunk_char_limit(requested_limit: int) -> int:
    model_limit = model_config_service.summary_safe_input_chars()
    return max(3000, min(requested_limit, model_limit))

def _is_fallback_summary(payload: dict[str, Any], fallback: dict[str, Any]) -> bool:
    return (
        _normalize_text(str(payload.get("summary", ""))) == _normalize_text(str(fallback.get("summary", "")))
        and _normalize_text(str(payload.get("story_progress", ""))) == _normalize_text(str(fallback.get("story_progress", "")))
    )

def _chunk_summary_length_instruction() -> tuple[str, int]:
    upper = max(260, min(420, int(model_config_service.summary_char_budget(reserve_ratio=0.55) * 0.42)))
    lower = max(140, int(upper * 0.55))
    return f"{lower}-{upper}字", upper

def _synthesis_length_instruction() -> dict[str, str]:
    char_budget = model_config_service.summary_char_budget(reserve_ratio=0.2)
    synopsis_high = max(500, int(char_budget * 0.8))
    background_high = max(700, int(char_budget * 1.2))
    narrative_high = max(900, int(char_budget * 1.5))
    return {
        "synopsis": f"{max(320, int(synopsis_high * 0.55))}-{synopsis_high}字",
        "background": f"{max(450, int(background_high * 0.55))}-{background_high}字",
        "narrative": f"{max(600, int(narrative_high * 0.55))}-{narrative_high}字",
    }

COMMON_REALM_TERMS = [
    "序列9", "序列8", "序列7", "序列6", "序列5", "序列4", "序列3", "序列2", "序列1", "序列0",
    "炼气", "筑基", "结丹", "金丹", "元婴", "化神", "炼虚", "合体", "大乘", "渡劫",
    "后天", "先天", "宗师", "大宗师", "武圣", "天人",
]
COMMON_WEAPON_TERMS = [
    "左轮", "手枪", "长枪", "短刀", "匕首", "剑", "飞剑", "法杖", "符箓", "符纸", "丹炉", "封印物", "神奇物品",
]
COMMON_RESOURCE_TERMS = [
    "魔药", "配方", "鬼鲨血", "非凡特性", "灵石", "丹药", "药剂", "材料", "符咒", "草药", "封印物",
]

def _extract_power_keywords_from_text(text: str) -> dict[str, list[str]]:
    joined = text or ""
    realms: list[str] = []
    for item in COMMON_REALM_TERMS:
        if item in joined and item not in realms:
            realms.append(item)
    realms.extend(
        [
            item
            for item in re.findall(r"序列\s*[0-9]", joined)
            if item.replace(" ", "") not in realms
        ]
    )
    weapons = [item for item in COMMON_WEAPON_TERMS if item in joined]
    resources = [item for item in COMMON_RESOURCE_TERMS if item in joined]
    return {
        "realms": realms[:20],
        "weapons": list(dict.fromkeys(weapons))[:12],
        "resources": list(dict.fromkeys(resources))[:12],
    }

def _chapter_title(order: int, title: str) -> str:
    cleaned = _normalize_text(title)
    return cleaned or f"第{order}章"

def _extract_json_object(text: str) -> Any:
    if not text:
        raise ValueError("empty LLM response")
    match = JSON_BLOCK_PATTERN.search(text)
    candidate = match.group(1) if match else text.strip()
    start = min((idx for idx in (candidate.find("{"), candidate.find("[")) if idx >= 0), default=-1)
    end_obj = candidate.rfind("}")
    end_arr = candidate.rfind("]")
    end = max(end_obj, end_arr)
    if start >= 0 and end > start:
        candidate = candidate[start : end + 1]
    return json.loads(candidate)

def _decode_json_string_fragment(value: str) -> str:
    try:
        return json.loads(f'"{value}"')
    except Exception:
        return value.replace('\\"', '"').replace("\\n", "\n").replace("\\t", "\t").strip()

def _extract_string_field(text: str, field: str) -> str:
    match = re.search(rf'"{re.escape(field)}"\s*:\s*"((?:\\.|[^"\\])*)"', text, re.S)
    if not match:
        return ""
    return _decode_json_string_fragment(match.group(1)).strip()

def _extract_unterminated_string_field(text: str, field: str) -> str:
    anchor = re.search(rf'"{re.escape(field)}"\s*:\s*"', text, re.S)
    if not anchor:
        return ""
    remainder = text[anchor.end() :]
    boundary_match = re.search(r'(?=\n\s*"[A-Za-z_][A-Za-z0-9_]*"\s*:)|(?=\n\s*\})|(?=\Z)', remainder, re.S)
    raw = remainder[: boundary_match.start()] if boundary_match else remainder
    raw = raw.strip().rstrip(",")
    if not raw:
        return ""
    return _decode_json_string_fragment(raw).strip()

def _extract_array_field(text: str, field: str, *, limit: int = 6) -> list[str]:
    match = re.search(rf'"{re.escape(field)}"\s*:\s*\[(.*?)\]', text, re.S)
    if not match:
        return []
    body = match.group(1)
    values = re.findall(r'"((?:\\.|[^"\\])*)"', body, re.S)
    return [_decode_json_string_fragment(item).strip() for item in values[:limit] if item.strip()]

def _salvage_partial_chunk_payload(text: str, fallback: dict[str, Any]) -> dict[str, Any]:
    candidate = text.strip()
    if candidate.startswith("```"):
        candidate = re.sub(r"^```(?:json)?\s*", "", candidate, flags=re.I)
        candidate = re.sub(r"\s*```$", "", candidate)

    summary = _extract_string_field(candidate, "summary")
    story_progress = _extract_string_field(candidate, "story_progress")
    if not summary:
        summary = _extract_unterminated_string_field(candidate, "summary")
    if not story_progress:
        story_progress = _extract_unterminated_string_field(candidate, "story_progress")
    if not summary and not story_progress:
        return fallback

    salvaged = dict(fallback)
    if summary:
        salvaged["summary"] = summary[:420]
    if story_progress:
        salvaged["story_progress"] = story_progress[:240]

    for field_name, limit in (
        ("world_facts", 4),
        ("history_facts", 4),
        ("power_facts", 4),
        ("faction_facts", 4),
        ("location_facts", 4),
        ("character_facts", 6),
        ("key_events", 6),
        ("public_facts", 4),
        ("hidden_facts", 4),
        ("active_characters", 6),
        ("present_factions", 4),
        ("present_locations", 4),
        ("visible_items", 4),
        ("abilities_used", 4),
        ("public_channel_hooks", 4),
        ("private_channel_hooks", 4),
        ("usable_for", 4),
        ("style_notes", 4),
        ("tags", 6),
    ):
        values = _extract_array_field(candidate, field_name, limit=limit)
        if values:
            salvaged[field_name] = values

    for field_name in ("source_type", "visibility"):
        value = _extract_string_field(candidate, field_name)
        if value:
            salvaged[field_name] = value[:40]

    return salvaged

def _coerce_nonstandard_json_payload(payload: Any, fallback: dict[str, Any]) -> dict[str, Any]:
    if isinstance(payload, dict):
        merged = dict(fallback)
        merged.update(payload)
        return merged
    if not isinstance(payload, list):
        return fallback

    extracted_facts: list[str] = []
    tags: list[str] = []
    for item in payload:
        if isinstance(item, str):
            if item.strip():
                extracted_facts.append(_safe_str(item, 120))
            continue
        if not isinstance(item, dict):
            continue
        if item.get("fact"):
            extracted_facts.append(_safe_str(item.get("fact"), 120))
        if item.get("facts") and isinstance(item.get("facts"), list):
            for fact in item.get("facts", []):
                if isinstance(fact, dict) and fact.get("fact"):
                    extracted_facts.append(_safe_str(fact.get("fact"), 120))
                elif isinstance(fact, str):
                    extracted_facts.append(_safe_str(fact, 120))
        if item.get("chapter_name"):
            tags.append(_safe_str(item.get("chapter_name"), 60))

    extracted_facts = [item for item in extracted_facts if item]
    if not extracted_facts:
        return fallback

    summary = "；".join(extracted_facts[:6])
    return {
        **fallback,
        "summary": summary[:360],
        "story_progress": extracted_facts[0][:180],
        "character_facts": extracted_facts[:8],
        "key_events": extracted_facts[:8],
        "tags": tags[:6],
    }

def split_novel_into_chapters(text: str) -> List[RawChapter]:
    matches = list(CHAPTER_HEADER_PATTERN.finditer(text))
    chapters: List[RawChapter] = []
    if not matches:
        chunk_chars = 12000
        order = 1
        for start in range(0, len(text), chunk_chars):
            body = text[start : start + chunk_chars].strip()
            if not body:
                continue
            chapters.append(
                RawChapter(
                    chapter_id=f"chapter-{order}",
                    title=f"第{order}段",
                    order=order,
                    text=body,
                    start_offset=start,
                    end_offset=min(len(text), start + len(body)),
                )
            )
            order += 1
        return chapters

    for order, match in enumerate(matches, start=1):
        start_offset = match.end()
        end_offset = matches[order].start() if order < len(matches) else len(text)
        title = _chapter_title(order, match.group("title"))
        body = text[start_offset:end_offset].strip()
        if not body:
            continue
        chapters.append(
            RawChapter(
                chapter_id=f"chapter-{order}",
                title=title,
                order=order,
                text=body,
                start_offset=match.start(),
                end_offset=end_offset,
            )
        )
    return chapters

def group_chapters_into_chunks(chapters: Sequence[RawChapter], chapters_per_chunk: int, max_chars_per_chunk: int) -> List[ChunkBundle]:
    bundles: List[ChunkBundle] = []
    current: List[RawChapter] = []
    current_chars = 0

    def flush() -> None:
        nonlocal current, current_chars
        if not current:
            return
        first = current[0]
        last = current[-1]
        order = len(bundles) + 1
        title = f"{first.title} - {last.title}" if first.chapter_id != last.chapter_id else first.title
        text = "\n\n".join(f"[{item.title}]\n{item.text}" for item in current)
        bundles.append(
            ChunkBundle(
                chunk_id=f"chunk-{order}",
                order=order,
                title=title,
                chapter_ids=[item.chapter_id for item in current],
                chapter_range=f"{first.title} -> {last.title}",
                chapter_titles=[item.title for item in current],
                text=text,
                source_start_offset=first.start_offset,
                source_end_offset=last.end_offset,
            )
        )
        current = []
        current_chars = 0

    for chapter in chapters:
        chapter_chars = len(chapter.text)
        would_overflow = current and (len(current) >= chapters_per_chunk or current_chars + chapter_chars > max_chars_per_chunk)
        if would_overflow:
            flush()
        current.append(chapter)
        current_chars += chapter_chars
    flush()
    return bundles

def prepare_chunk_bundles(
    text: str,
    *,
    chapters_per_chunk: int = DEFAULT_CHAPTERS_PER_CHUNK,
    max_chars_per_chunk: int = DEFAULT_MAX_CHARS_PER_CHUNK,
) -> tuple[List[RawChapter], List[ChunkBundle]]:
    chapters = split_novel_into_chapters(text)
    bundles = group_chapters_into_chunks(
        chapters,
        chapters_per_chunk=chapters_per_chunk,
        max_chars_per_chunk=_adaptive_chunk_char_limit(max_chars_per_chunk),
    )
    return chapters, bundles

async def _generate_json(prompt: str, fallback: dict[str, Any], max_output_tokens: int | None = None) -> dict[str, Any]:
    response = await llm_client.generate(
        prompt,
        fallback=json.dumps(fallback, ensure_ascii=False),
        max_output_tokens=max_output_tokens or model_config_service.max_output_tokens(),
        timeout_seconds=model_config_service.summary_timeout_seconds(),
    )
    if not response:
        return fallback
    try:
        payload = _extract_json_object(response)
        return _coerce_nonstandard_json_payload(payload, fallback)
    except Exception as exc:
        with PREPROCESS_LOG.open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    {
                        "stage": "json_parse_failed",
                        "error_type": type(exc).__name__,
                        "error": str(exc)[:400],
                        "response_head": response[:800],
                        "prompt_head": prompt[:500],
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
        salvaged = _salvage_partial_chunk_payload(response, fallback)
        return salvaged

async def _summarize_chunk_payload(title: str, chunk: ChunkBundle) -> dict[str, Any]:
    summary_instruction, _ = _chunk_summary_length_instruction()
    def build_prompt(clipped_text: str) -> str:
        return f"""
你是小说知识库构建器。你的任务不是文学评论，而是为 AI 游戏提取稳定、可复用的事实。
请阅读下面这一段小说正文，并输出严格 JSON。

要求：
1. 只保留该分块内明确出现或可高置信推断的事实，不要发明人物和设定。
2. 人名、势力名、地点名尽量保持原文叫法。
3. key_events 要写成具体事件，不要写抽象概念。
4. power_facts 专门提炼修炼体系、序列、能力、晋升、代价、法宝等。
5. 如果这一段没有相关信息，对应字段返回空数组。
6. summary 只写紧凑摘要，不要超过 {summary_instruction}。
7. 除 summary 与 story_progress 外，其余数组字段每项尽量不超过 32 字，每个数组最多 6 项。
8. 必须返回单个 JSON 对象，不要返回数组，不要附加解释文字。

返回 JSON 结构：
{{
  "summary": "该分块的剧情摘要，{summary_instruction}",
  "story_progress": "这一段对整本书主线推进的作用",
  "world_facts": ["..."],
  "history_facts": ["..."],
  "power_facts": ["..."],
  "faction_facts": ["..."],
  "location_facts": ["..."],
  "character_facts": ["..."],
  "key_events": ["..."],
  "tags": ["..."]
}}

小说：{title}
分块：{chunk.title}
章节范围：{chunk.chapter_range}
正文：
{clipped_text}
""".strip()

    primary_limit = _adaptive_chunk_char_limit(len(chunk.text))
    prompt = build_prompt(_clip_text(chunk.text, primary_limit))
    payload = await _generate_json(
        prompt,
        CHUNK_SUMMARY_FALLBACK,
        max_output_tokens=model_config_service.max_output_tokens(),
    )
    if not _is_fallback_summary(payload, CHUNK_SUMMARY_FALLBACK):
        return payload

    retry_limit = max(2400, int(primary_limit * 0.65))
    retry_prompt = build_prompt(_clip_text(chunk.text, retry_limit))
    retry_budget = max(512, int(model_config_service.max_output_tokens() * 0.85))
    retry_payload = await _generate_json(retry_prompt, CHUNK_SUMMARY_FALLBACK, max_output_tokens=retry_budget)
    if _is_fallback_summary(retry_payload, CHUNK_SUMMARY_FALLBACK):
        with PREPROCESS_LOG.open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    {
                        "stage": "chunk_summary_failed",
                        "title": title,
                        "chunk_id": chunk.chunk_id,
                        "chapter_range": chunk.chapter_range,
                        "source_start_offset": chunk.source_start_offset,
                        "source_end_offset": chunk.source_end_offset,
                        "primary_limit": primary_limit,
                        "retry_limit": retry_limit,
                        "max_output_tokens": model_config_service.max_output_tokens(),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    return retry_payload

def _payload_to_chunk_summary(bundle: ChunkBundle, payload: dict[str, Any]) -> ChunkKnowledgeSummary:
    return ChunkKnowledgeSummary(
        chunk_id=bundle.chunk_id,
        title=bundle.title,
        order=bundle.order,
        chapter_range=bundle.chapter_range,
        chapter_ids=bundle.chapter_ids,
        source_start_offset=bundle.source_start_offset,
        source_end_offset=bundle.source_end_offset,
        summary=_safe_str(payload.get("summary"), 600),
        story_progress=_safe_str(payload.get("story_progress"), 400),
        world_facts=_safe_list(payload.get("world_facts"), 12),
        history_facts=_safe_list(payload.get("history_facts"), 12),
        power_facts=_safe_list(payload.get("power_facts"), 12),
        faction_facts=_safe_list(payload.get("faction_facts"), 12),
        location_facts=_safe_list(payload.get("location_facts"), 12),
        character_facts=_safe_list(payload.get("character_facts"), 12),
        key_events=_safe_list(payload.get("key_events"), 10),
        tags=_safe_list(payload.get("tags"), 10),
        raw_text_excerpt="",
    )

def summarize_chunk_sync(title: str, bundle: ChunkBundle) -> ChunkKnowledgeSummary:
    return asyncio.run(summarize_chunk_async(title, bundle))

def build_condensed_artifact(
    chapters: Sequence[RawChapter],
    chunk_summaries: Sequence[ChunkKnowledgeSummary],
    *,
    target_words: int = DEFAULT_TARGET_WORDS,
) -> CondensedArtifact:
    per_chunk_text = [
        f"{item.title}\n剧情摘要：{item.summary}\n主线推进：{item.story_progress}\n关键事件：{'；'.join(item.key_events)}"
        for item in chunk_summaries
    ]
    condensed_text = "\n\n".join(per_chunk_text)
    current_words = _token_count(condensed_text)
    if target_words > 0 and current_words > target_words:
        ratio = max(target_words / current_words, 0.15)
        limited_count = max(1, int(len(chunk_summaries) * ratio))
        selected = list(chunk_summaries[:limited_count])
        condensed_text = "\n\n".join(
            f"{item.title}\n剧情摘要：{item.summary}\n主线推进：{item.story_progress}\n关键事件：{'；'.join(item.key_events)}"
            for item in selected
        )
    else:
        selected = list(chunk_summaries)

    salient_terms: List[str] = []
    for item in chunk_summaries:
        for tag in item.tags:
            if tag not in salient_terms:
                salient_terms.append(tag)

    return CondensedArtifact(
        synopsis="\n".join(item.summary for item in list(chunk_summaries)[:2]),
        background_digest="\n".join(item.summary for item in list(chunk_summaries)[: min(3, len(chunk_summaries))]),
        narrative_digest="\n".join(item.story_progress for item in chunk_summaries if item.story_progress)[:3000],
        salient_terms=salient_terms[:60],
        selected_sentences=[item.summary for item in selected if item.summary],
        stage_chunks=[item.summary for item in chunk_summaries if item.summary],
        condensed_text=condensed_text,
        chapter_titles=[chapter.title for chapter in chapters],
        chapters=[
            ChapterSlice(
                chapter_id=chapter.chapter_id,
                title=chapter.title,
                order=chapter.order,
                start_offset=chapter.start_offset,
                end_offset=chapter.end_offset,
                text_preview=_shorten(chapter.text, 180),
            )
            for chapter in chapters
        ],
        chunk_summaries=list(chunk_summaries),
    )

async def _synthesize_global_knowledge(title: str, chunk_summaries: List[dict[str, Any]]) -> dict[str, Any]:
    serialized = json.dumps(chunk_summaries, ensure_ascii=False, indent=2)
    synthesis_lengths = _synthesis_length_instruction()
    prompt = f"""
你是小说世界设定编辑器。你将根据多个分块总结，构建一份供 AI 文字游戏使用的通用知识库。
要求：
1. 所有字段只基于已有分块事实，禁止编造。
2. 尽量提取完整背景历史、主线剧情、力量体系、关键人物、势力、地点、重要剧情节点。
3. 角色必须是真实小说角色，名字不能抽象化。
4. event_templates 必须是原著中的关键事件节点，而不是泛泛阶段名。
5. 所有数组尽量去重，优先保留高频、高重要度事实。
6. power_system 必须尽量填写；即使信息不完整，也要根据 chunk 里的 power_facts、角色 level、visible_items 组织出最接近原著的力量体系。
7. 输出严格 JSON，不要解释。

返回 JSON 结构：
{{
  "synopsis": "全书概括，{synthesis_lengths["synopsis"]}",
  "background_digest": "世界背景与历史发展，{synthesis_lengths["background"]}",
  "narrative_digest": "主线剧情发展概括，{synthesis_lengths["narrative"]}",
  "salient_terms": ["..."],
  "world": {{
    "setting": "",
    "tone": "",
    "core_conflicts": ["..."],
    "core_rules": ["..."],
    "taboos": ["..."],
    "history_overview": "",
    "story_overview": "",
    "themes": ["..."]
  }},
  "power_system": {{
    "system_name": "",
    "overview": "",
    "realms": [{{"name": "", "description": "", "advancement_requirements": ["..."], "common_representatives": ["..."]}}],
    "advancement_signals": ["..."],
    "common_weapons": ["..."],
    "special_resources": ["..."],
    "risk_notes": ["..."],
    "system_rules": ["..."]
  }},
  "timeline": [{{"label": "", "summary": "", "importance": "major", "stage": "early|mid|late", "related_characters": ["..."], "related_locations": ["..."]}}],
  "characters": [{{"name": "", "aliases": ["..."], "identity": "", "faction": "", "level": "必须是原著中的明确境界/序列/职业标签", "detailed_background": "", "current_status": "", "role": "", "personality": "", "goals": ["..."], "relationships": [{{"target": "", "relation": ""}}], "speech_style": "", "first_impression": "", "public_image": "", "hidden_traits": ["..."]}}],
  "factions": [{{"name": "", "description": "", "alignment": "ally|neutral|hostile", "core_members": ["..."], "goals": ["..."], "territory": ["..."]}}],
  "locations": [{{"name": "", "description": "", "location_type": "", "danger_level": "low|medium|high", "controlling_faction": "", "related_events": ["..."], "notable_features": ["..."]}}],
  "event_templates": [{{"name": "", "stage": "early|mid|late", "summary": "", "involved_characters": ["..."], "related_locations": ["..."], "entry_roles": ["..."], "recommended_power": "", "stakes": ["..."], "trigger_context": "", "canonical_outcome": ""}}]
}}

小说：{title}
分块总结：
{serialized}
""".strip()
    return await _generate_json(prompt, FINAL_KNOWLEDGE_FALLBACK)

async def _synthesize_global_knowledge_full_v3(title: str, chunk_summaries: List[dict[str, Any]]) -> dict[str, Any]:
    payload = await _synthesize_global_knowledge_v2(title, chunk_summaries)
    world_payload = await _synthesize_world_background_v3(title, chunk_summaries)
    power_payload = await _synthesize_power_system_v3(title, chunk_summaries)
    if isinstance(world_payload.get("world"), dict):
        merged_world = dict(payload.get("world", {}) if isinstance(payload.get("world"), dict) else {})
        merged_world.update(world_payload["world"])
        payload["world"] = merged_world
    if isinstance(power_payload.get("power_system"), dict):
        merged_power = dict(payload.get("power_system", {}) if isinstance(payload.get("power_system"), dict) else {})
        merged_power.update(power_payload["power_system"])
        payload["power_system"] = merged_power
    return payload

def _fallback_character_fact_to_card(text: str, index: int) -> CharacterCard:
    pieces = [part.strip() for part in re.split(r"[：:，,；;]", text) if part.strip()]
    name = pieces[0][:16] if pieces else f"角色{index}"
    return CharacterCard(name=name, identity=_shorten(text, 180), role="关键角色", first_impression=_shorten(text, 120))

def _build_world_spec(payload: dict[str, Any], condensed: CondensedArtifact) -> WorldSpec:
    world_data = payload.get("world", {}) if isinstance(payload.get("world"), dict) else {}
    return WorldSpec(
        setting=_safe_str(world_data.get("setting") or payload.get("background_digest") or condensed.background_digest, 500),
        tone=_safe_str(world_data.get("tone"), 80),
        core_conflicts=_safe_list(world_data.get("core_conflicts"), 10),
        core_rules=_safe_list(world_data.get("core_rules"), 12),
        taboos=_safe_list(world_data.get("taboos"), 10),
        history_overview=_safe_str(world_data.get("history_overview") or payload.get("background_digest"), 1200),
        story_overview=_safe_str(world_data.get("story_overview") or payload.get("narrative_digest"), 1200),
        themes=_safe_list(world_data.get("themes"), 10),
    )

def _build_power_spec(payload: dict[str, Any]) -> PowerSystemSpec:
    power_data = payload.get("power_system", {}) if isinstance(payload.get("power_system"), dict) else {}
    realms_data = power_data.get("realms", []) if isinstance(power_data.get("realms"), list) else []
    realms: List[RealmLevel] = []
    for index, item in enumerate(realms_data, start=1):
        if not isinstance(item, dict):
            continue
        name = _safe_str(item.get("name"), 60)
        if not name:
            continue
        realms.append(
            RealmLevel(
                rank=index,
                name=name,
                description=_safe_str(item.get("description"), 200),
                advancement_requirements=_safe_list(item.get("advancement_requirements"), 6),
                common_representatives=_safe_list(item.get("common_representatives"), 5),
            )
        )
    return PowerSystemSpec(
        system_name=_safe_str(power_data.get("system_name"), 120),
        overview=_safe_str(power_data.get("overview"), 1200),
        realms=realms,
        advancement_signals=_safe_list(power_data.get("advancement_signals"), 10),
        common_weapons=_safe_list(power_data.get("common_weapons"), 12),
        special_resources=_safe_list(power_data.get("special_resources"), 12),
        risk_notes=_safe_list(power_data.get("risk_notes"), 10),
        system_rules=_safe_list(power_data.get("system_rules"), 12),
    )

def _build_timeline(payload: dict[str, Any]) -> List[TimelineEvent]:
    timeline_data = payload.get("timeline", []) if isinstance(payload.get("timeline"), list) else []
    events: List[TimelineEvent] = []
    for index, item in enumerate(timeline_data, start=1):
        if not isinstance(item, dict):
            continue
        label = _safe_str(item.get("label"), 120)
        summary = _safe_str(item.get("summary"), 240)
        if not label or not summary:
            continue
        events.append(
            TimelineEvent(
                order=index,
                label=label,
                summary=summary,
                importance=_safe_str(item.get("importance"), 40) or "major",
                stage=_safe_str(item.get("stage"), 40) or "mid",
                related_characters=_safe_list(item.get("related_characters"), 6),
                related_locations=_safe_list(item.get("related_locations"), 4),
            )
        )
    return events

def _build_characters(payload: dict[str, Any]) -> List[CharacterCard]:
    data = payload.get("characters", []) if isinstance(payload.get("characters"), list) else []
    characters: List[CharacterCard] = []
    seen: set[str] = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        name = _safe_str(item.get("name"), 40)
        if not name or name in seen:
            continue
        seen.add(name)
        relationships = []
        raw_relationships = item.get("relationships", []) if isinstance(item.get("relationships"), list) else []
        for relation in raw_relationships:
            if not isinstance(relation, dict):
                continue
            target = _safe_str(relation.get("target"), 40)
            rel = _safe_str(relation.get("relation"), 80)
            if target and rel:
                relationships.append(CharacterRelation(target=target, relation=rel))
        characters.append(
            CharacterCard(
                name=name,
                aliases=_safe_list(item.get("aliases"), 6),
                identity=_safe_str(item.get("identity"), 240),
                faction=_safe_str(item.get("faction"), 80),
                level=_safe_str(item.get("level"), 80),
                detailed_background=_safe_str(item.get("detailed_background"), 320),
                current_status=_safe_str(item.get("current_status"), 160),
                role=_safe_str(item.get("role"), 80),
                personality=_safe_str(item.get("personality"), 160),
                goals=_safe_list(item.get("goals"), 6),
                relationships=relationships,
                speech_style=_safe_str(item.get("speech_style"), 160),
                first_impression=_safe_str(item.get("first_impression"), 160),
                public_image=_safe_str(item.get("public_image"), 160),
                hidden_traits=_safe_list(item.get("hidden_traits"), 6),
            )
        )
    if characters:
        return characters[:20]

    facts = []
    for chunk in payload.get("_chunk_summaries", []):
        if isinstance(chunk, dict):
            facts.extend(_safe_list(chunk.get("character_facts"), 20))
    return [_fallback_character_fact_to_card(text, idx) for idx, text in enumerate(facts[:12], start=1)]

def _build_factions(payload: dict[str, Any]) -> List[FactionCard]:
    data = payload.get("factions", []) if isinstance(payload.get("factions"), list) else []
    factions: List[FactionCard] = []
    seen: set[str] = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        name = _safe_str(item.get("name"), 60)
        if not name or name in seen:
            continue
        seen.add(name)
        factions.append(
            FactionCard(
                name=name,
                description=_safe_str(item.get("description"), 240),
                alignment=_safe_str(item.get("alignment"), 20) or "neutral",
                core_members=_safe_list(item.get("core_members"), 8),
                goals=_safe_list(item.get("goals"), 6),
                territory=_safe_list(item.get("territory"), 6),
            )
        )
    return factions[:12]

def _build_locations(payload: dict[str, Any]) -> List[LocationCard]:
    data = payload.get("locations", []) if isinstance(payload.get("locations"), list) else []
    locations: List[LocationCard] = []
    seen: set[str] = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        name = _safe_str(item.get("name"), 80)
        if not name or name in seen:
            continue
        seen.add(name)
        locations.append(
            LocationCard(
                name=name,
                description=_safe_str(item.get("description"), 240),
                location_type=_safe_str(item.get("location_type"), 80),
                danger_level=_safe_str(item.get("danger_level"), 20) or "medium",
                controlling_faction=_safe_str(item.get("controlling_faction"), 80),
                related_events=_safe_list(item.get("related_events"), 6),
                notable_features=_safe_list(item.get("notable_features"), 6),
            )
        )
    return locations[:16]

def _build_event_templates(payload: dict[str, Any], timeline: List[TimelineEvent], power_system: PowerSystemSpec) -> List[EventTemplate]:
    data = payload.get("event_templates", []) if isinstance(payload.get("event_templates"), list) else []
    events: List[EventTemplate] = []
    default_power = power_system.realms[min(len(power_system.realms) - 1, 2)].name if power_system.realms else "中层战力"
    for index, item in enumerate(data, start=1):
        if not isinstance(item, dict):
            continue
        name = _safe_str(item.get("name"), 120)
        summary = _safe_str(item.get("summary"), 240)
        if not name or not summary:
            continue
        events.append(
            EventTemplate(
                event_id=f"event-{index}",
                name=name,
                stage=_safe_str(item.get("stage"), 40) or "mid",
                summary=summary,
                involved_characters=_safe_list(item.get("involved_characters"), 8),
                related_locations=_safe_list(item.get("related_locations"), 5),
                entry_roles=_safe_list(item.get("entry_roles"), 5),
                recommended_power=_safe_str(item.get("recommended_power"), 80) or default_power,
                stakes=_safe_list(item.get("stakes"), 6),
                trigger_context=_safe_str(item.get("trigger_context"), 200),
                canonical_outcome=_safe_str(item.get("canonical_outcome"), 220),
            )
        )
    if events:
        return events[:10]

    fallback_events: List[EventTemplate] = []
    for item in timeline[:6]:
        fallback_events.append(
            EventTemplate(
                event_id=f"event-{item.order}",
                name=item.label,
                stage=item.stage,
                summary=item.summary,
                involved_characters=item.related_characters,
                related_locations=item.related_locations,
                entry_roles=["调查者", "旁观者", "势力成员"],
                recommended_power=default_power,
                stakes=[item.summary],
                trigger_context=item.summary,
                canonical_outcome=item.summary,
            )
        )
    return fallback_events

def _build_rag_chunks(chunk_summaries: Sequence[ChunkKnowledgeSummary], characters: List[CharacterCard], factions: List[FactionCard], locations: List[LocationCard], events: List[EventTemplate]) -> List[RagChunk]:
    character_names = {item.name for item in characters}
    faction_names = {item.name for item in factions}
    location_names = {item.name for item in locations}
    event_names = {item.name for item in events}
    rag_chunks: List[RagChunk] = []
    for item in chunk_summaries:
        text_parts = [item.summary, item.story_progress]
        for bucket in (item.world_facts, item.history_facts, item.power_facts, item.faction_facts, item.location_facts, item.character_facts, item.key_events):
            text_parts.extend(bucket)
        text = "\n".join(part for part in text_parts if part)
        rag_chunks.append(
            RagChunk(
                chunk_id=item.chunk_id,
                text=text,
                raw_excerpt=item.raw_text_excerpt,
                tags=item.tags[:12],
                character_refs=[name for name in character_names if name in text][:8],
                faction_refs=[name for name in faction_names if name in text][:6],
                location_refs=[name for name in location_names if name in text][:6],
                event_refs=[name for name in event_names if name in text][:6],
                chapter_range=item.chapter_range,
                chapter_ids=item.chapter_ids,
                source_start_offset=item.source_start_offset,
                source_end_offset=item.source_end_offset,
            )
        )
    return rag_chunks

async def _extract_chunk_fact_payload_v2(title: str, chunk: ChunkBundle) -> dict[str, Any]:
    summary_instruction, _ = _chunk_summary_length_instruction()

    prompt = f"""
你是小说知识库构建器，当前任务是“章节事实抽取”。
请阅读下面这段小说正文，只输出严格 JSON，供后续事件节点抽取和游戏化导出使用。

要求：
1. 只写高置信事实，不要文学评论。
2. 人名、地点、势力、境界、职业、武器、法宝名称尽量保持原文。
3. public_channel_hooks / private_channel_hooks 必须写成可直接驱动 NPC 发言或私聊的触发点。
4. summary 只写紧凑摘要，不要超过 {summary_instruction}。
5. summary 与 story_progress 必填；其余字段没有内容可以返回空数组。
6. 除 summary 与 story_progress 外，数组字段每项尽量不超过 24 字，每个数组最多 4 项。
7. 必须返回单个 JSON 对象，不要使用 ```json 代码块，不要附加任何解释。

返回 JSON：
{{
  "summary": "分块剧情摘要，{summary_instruction}",
  "story_progress": "这段内容对主线推进的作用",
  "power_facts": ["..."],
  "key_events": ["..."],
  "active_characters": ["..."],
  "present_locations": ["..."],
  "visible_items": ["..."],
  "public_channel_hooks": ["..."],
  "private_channel_hooks": ["..."],
  "tags": ["..."]
}}

小说：{title}
分块：{chunk.title}
章节范围：{chunk.chapter_range}
正文：
{_clip_text(chunk.text, _adaptive_chunk_char_limit(len(chunk.text)))}
""".strip()
    return await _generate_json(prompt, CHUNK_SUMMARY_FALLBACK, max_output_tokens=model_config_service.max_output_tokens())

async def _extract_chunk_min_payload_v2(title: str, chunk: ChunkBundle) -> dict[str, Any]:
    prompt = f"""
你是小说知识库构建器。上一次结构化抽取失败了，这一次只做极简抽取。

要求：
1. 只返回单个 JSON 对象。
2. summary 必须在 120-220 字之间。
3. story_progress 用 1-2 句说明这一段对主线的作用。
4. key_events / active_characters / present_locations / power_facts / tags 没有就返回空数组。
5. 不要使用 ```json 代码块，不要附加解释。

返回 JSON：
{{
  "summary": "",
  "story_progress": "",
  "key_events": ["..."],
  "active_characters": ["..."],
  "present_locations": ["..."],
  "power_facts": ["..."],
  "tags": ["..."]
}}

小说：{title}
分块：{chunk.title}
章节范围：{chunk.chapter_range}
正文：
{_clip_text(chunk.text, max(2200, int(_adaptive_chunk_char_limit(len(chunk.text)) * 0.45)))}
""".strip()
    return await _generate_json(prompt, CHUNK_SUMMARY_FALLBACK, max_output_tokens=max(480, int(model_config_service.max_output_tokens() * 0.5)))

def _payload_to_chunk_summary_v2(bundle: ChunkBundle, payload: dict[str, Any]) -> ChunkKnowledgeSummary:
    return ChunkKnowledgeSummary(
        chunk_id=bundle.chunk_id,
        title=bundle.title,
        order=bundle.order,
        chapter_range=bundle.chapter_range,
        chapter_ids=bundle.chapter_ids,
        source_start_offset=bundle.source_start_offset,
        source_end_offset=bundle.source_end_offset,
        summary=_safe_str(payload.get("summary"), 600),
        story_progress=_safe_str(payload.get("story_progress"), 400),
        world_facts=_safe_list(payload.get("world_facts"), 12),
        history_facts=_safe_list(payload.get("history_facts"), 12),
        power_facts=_safe_list(payload.get("power_facts"), 12),
        faction_facts=_safe_list(payload.get("faction_facts"), 12),
        location_facts=_safe_list(payload.get("location_facts"), 12),
        character_facts=_safe_list(payload.get("character_facts"), 12),
        key_events=_safe_list(payload.get("key_events"), 10),
        public_facts=_safe_list(payload.get("public_facts"), 10),
        hidden_facts=_safe_list(payload.get("hidden_facts"), 10),
        active_characters=_safe_list(payload.get("active_characters"), 10),
        present_factions=_safe_list(payload.get("present_factions"), 8),
        present_locations=_safe_list(payload.get("present_locations"), 8),
        visible_items=_safe_list(payload.get("visible_items"), 10),
        abilities_used=_safe_list(payload.get("abilities_used"), 10),
        public_channel_hooks=_safe_list(payload.get("public_channel_hooks"), 8),
        private_channel_hooks=_safe_list(payload.get("private_channel_hooks"), 8),
        source_type=_safe_str(payload.get("source_type"), 40) or "narrative",
        visibility=_normalize_visibility(payload.get("visibility")),
        usable_for=_safe_list(payload.get("usable_for"), 8),
        style_notes=_safe_list(payload.get("style_notes"), 8),
        tags=_safe_list(payload.get("tags"), 10),
        raw_text_excerpt="",
    )

async def summarize_chunk_async_v2(title: str, bundle: ChunkBundle) -> ChunkKnowledgeSummary:
    payload = await _extract_chunk_fact_payload_v2(title, bundle)
    if _is_fallback_summary(payload, CHUNK_SUMMARY_FALLBACK):
        retry_limit = max(2400, int(_adaptive_chunk_char_limit(len(bundle.text)) * 0.65))
        retry_summary_instruction, _ = _chunk_summary_length_instruction()
        retry_prompt = f"""
重新执行章节事实抽取，上一次输出不是合法的目标 JSON。
这一次必须满足：
1. 只返回单个 JSON 对象，禁止返回数组。
2. summary 不超过 {retry_summary_instruction}。
3. 每个数组字段最多 6 项。
4. 字段必须包含：summary, story_progress, world_facts, history_facts, power_facts, faction_facts, location_facts, character_facts, key_events, public_facts, hidden_facts, active_characters, present_factions, present_locations, visible_items, abilities_used, public_channel_hooks, private_channel_hooks, source_type, visibility, usable_for, style_notes, tags。
小说：{title}
分块：{bundle.title}
章节范围：{bundle.chapter_range}
正文：
{_clip_text(bundle.text, retry_limit)}
""".strip()
        payload = await _generate_json(retry_prompt, CHUNK_SUMMARY_FALLBACK, max_output_tokens=max(512, int(model_config_service.max_output_tokens() * 0.85)))
    if _is_fallback_summary(payload, CHUNK_SUMMARY_FALLBACK):
        payload = await _extract_chunk_min_payload_v2(title, bundle)
    return _payload_to_chunk_summary_v2(bundle, payload)

def summarize_chunk_sync_v2(title: str, bundle: ChunkBundle) -> ChunkKnowledgeSummary:
    return asyncio.run(summarize_chunk_async_v2(title, bundle))

def summarize_chunks_threaded_v2(
    title: str,
    bundles: Sequence[ChunkBundle],
    *,
    max_workers: int = DEFAULT_SUMMARY_WORKERS,
    progress_callback: ProgressCallback | None = None,
    chunk_persist_callback: ChunkPersistCallback | None = None,
) -> List[ChunkKnowledgeSummary]:
    if not llm_client.is_ready():
        raise RuntimeError("LLM is required for chapter-based novel preprocessing, but no active provider key is configured.")
    total = len(bundles)
    if total == 0:
        return []
    provider_name = model_config_service.active_provider_name()
    workers = max(1, min(max_workers, total))
    if provider_name == "glm":
        workers = 1
    if progress_callback:
        progress_callback({"stage": "chunk-summary", "done": 0, "total": total, "message": f"开始并发抽取 {total} 个章节块事实，线程数 {workers}，provider={provider_name}"})

    if workers == 1:
        ordered_results: List[ChunkKnowledgeSummary] = []
        for done, bundle in enumerate(bundles, start=1):
            summary = summarize_chunk_sync_v2(title, bundle)
            ordered_results.append(summary)
            if chunk_persist_callback:
                chunk_persist_callback(summary)
            if progress_callback:
                progress_callback({"stage": "chunk-summary", "done": done, "total": total, "chunk_id": bundle.chunk_id, "chunk_title": bundle.title, "message": f"已完成 {done}/{total}: {bundle.chunk_id}"})
        return ordered_results

    results: dict[int, ChunkKnowledgeSummary] = {}
    persist_buffer: dict[int, ChunkKnowledgeSummary] = {}
    next_persist_order = 1
    done = 0
    with DaemonThreadPoolExecutor(max_workers=workers, thread_name_prefix="knowledge-chunk-v2") as executor:
        future_map = {executor.submit(summarize_chunk_sync_v2, title, bundle): bundle for bundle in bundles}
        for future in as_completed(future_map):
            bundle = future_map[future]
            summary = future.result()
            results[bundle.order] = summary
            persist_buffer[bundle.order] = summary
            done += 1
            if chunk_persist_callback:
                while next_persist_order in persist_buffer:
                    chunk_persist_callback(persist_buffer.pop(next_persist_order))
                    next_persist_order += 1
            if progress_callback:
                progress_callback({"stage": "chunk-summary", "done": done, "total": total, "chunk_id": bundle.chunk_id, "chunk_title": bundle.title, "message": f"已完成 {done}/{total}: {bundle.chunk_id}"})
    return [results[index] for index in sorted(results)]

async def _synthesize_global_knowledge_v2(title: str, chunk_summaries: List[dict[str, Any]]) -> dict[str, Any]:
    serialized = json.dumps(chunk_summaries, ensure_ascii=False, indent=2)
    synthesis_lengths = _synthesis_length_instruction()
    prompt = f"""
你是小说世界知识库编辑器。你将根据多个“章节事实卡”构建一份可直接驱动 AI 文字游戏的运行型知识库。

要求：
1. 所有字段只基于已有事实卡，不要编造。
2. characters 必须是真实角色，level 必须是原著中的正式境界/序列/职业标签。
3. event_templates 必须是原著中的可玩关键事件节点，不是抽象阶段名。
4. game_nodes 要能够直接作为游戏开局或阶段节点使用。
5. 输出严格 JSON。

返回 JSON：
{{
  "synopsis": "全书概括，{synthesis_lengths['synopsis']}",
  "background_digest": "世界背景与历史发展，{synthesis_lengths['background']}",
  "narrative_digest": "主线剧情发展概括，{synthesis_lengths['narrative']}",
  "salient_terms": ["..."],
  "world": {{
    "setting": "",
    "tone": "",
    "core_conflicts": ["..."],
    "core_rules": ["..."],
    "taboos": ["..."],
    "history_overview": "",
    "story_overview": "",
    "themes": ["..."]
  }},
  "power_system": {{
    "system_name": "",
    "overview": "",
    "realms": [{{"name": "", "description": "", "advancement_requirements": ["..."], "common_representatives": ["..."], "combat_expectation": "", "social_status": "", "signature_items": ["..."]}}],
    "realm_order": ["..."],
    "realm_aliases": {{}},
    "advancement_signals": ["..."],
    "common_weapons": ["..."],
    "special_resources": ["..."],
    "resource_types": ["..."],
    "allowed_common_weapons_by_realm": {{}},
    "risk_notes": ["..."],
    "system_rules": ["..."],
    "cross_world_adapter": ["..."]
  }},
  "timeline": [{{"label": "", "summary": "", "importance": "major", "stage": "early|mid|late", "related_characters": ["..."], "related_locations": ["..."]}}],
  "characters": [{{"name": "", "aliases": ["..."], "identity": "", "faction": "", "level": "", "canonical_power": "", "detailed_background": "", "current_status": "", "role": "", "personality": "", "goals": ["..."], "relationships": [{{"target": "", "relation": ""}}], "speech_style": "", "public_chat_style": "", "private_chat_style": "", "first_impression": "", "public_image": "", "hidden_traits": ["..."], "signature_items": ["..."], "knowledge_scope": ["..."], "secret_knowledge": ["..."], "default_attitude_to_player_roles": {{}}, "event_presence": ["..."], "event_goals": {{}}, "trigger_lines": ["..."]}}],
  "factions": [{{"name": "", "description": "", "alignment": "ally|neutral|hostile", "core_members": ["..."], "goals": ["..."], "territory": ["..."]}}],
  "locations": [{{"name": "", "description": "", "location_type": "", "danger_level": "low|medium|high", "controlling_faction": "", "related_events": ["..."], "notable_features": ["..."]}}],
  "event_templates": [{{"name": "", "stage": "early|mid|late", "summary": "", "involved_characters": ["..."], "related_locations": ["..."], "entry_roles": ["..."], "recommended_power": "", "stakes": ["..."], "trigger_context": "", "canonical_outcome": "", "entry_scene": "", "immediate_goal": "", "survival_goal": "", "failure_conditions": ["..."], "phase_plan": [{{"phase": "", "summary": "", "objectives": ["..."], "danger_signals": ["..."]}}], "spawn_npcs": ["..."], "unlockable_npcs": ["..."], "public_channel_seed": ["..."], "suggested_opening_actions": ["..."], "allowed_actions": ["..."], "terminal_conditions": ["..."]}}],
  "game_nodes": [{{"event_id": "", "phase": "opening|investigation|conflict|resolution", "title": "", "scene_brief": "", "player_objective": "", "survival_goal": "", "allowed_actions": ["..."], "recommended_actions": ["..."], "active_npcs": ["..."], "unlockable_npcs": ["..."], "public_channel_context": ["..."], "private_chat_candidates": ["..."], "danger_level": "low|medium|high", "failure_conditions": ["..."], "terminal_conditions": ["..."], "next_node_candidates": ["..."], "rag_queries": ["..."]}}]
}}

小说：{title}
章节事实卡：
{serialized}
""".strip()
    return await _generate_json(prompt, FINAL_KNOWLEDGE_FALLBACK)

async def _synthesize_world_background_v3(title: str, chunk_summaries: List[dict[str, Any]]) -> dict[str, Any]:
    serialized = json.dumps(chunk_summaries, ensure_ascii=False, indent=2)
    lengths = _synthesis_length_instruction()
    prompt = f"""
你是小说世界设定编辑器。请只根据下面的章节事实卡，提炼这部小说的世界背景与历史结构。

要求：
1. 只基于事实卡，不要编造。
2. 重点梳理：时代背景、历史脉络、社会结构、组织/教会/门派规则、禁忌、叙事气质。
3. 如果是西幻/诡秘/蒸汽背景，不要误写成修仙；如果是修仙，不要误写成序列体系。
4. 输出严格 JSON，只返回 world 对象。

返回 JSON：
{{
  "world": {{
    "setting": "世界设定概述，{lengths['background']}",
    "tone": "",
    "genre": "",
    "era": "",
    "narrative_drive": "",
    "naming_style": "",
    "core_conflicts": ["..."],
    "core_rules": ["..."],
    "taboos": ["..."],
    "history_overview": "背景历史发展，{lengths['background']}",
    "story_overview": "主线故事框架，{lengths['narrative']}",
    "themes": ["..."]
  }}
}}

小说：{title}
章节事实卡：
{serialized}
""".strip()
    return await _generate_json(prompt, WORLD_SYNTHESIS_FALLBACK)

async def _synthesize_power_system_v3(title: str, chunk_summaries: List[dict[str, Any]]) -> dict[str, Any]:
    focused_cards = []
    for item in chunk_summaries:
        if not isinstance(item, dict):
            continue
        focused_cards.append(
            {
                "chunk_id": item.get("chunk_id"),
                "chapter_range": item.get("chapter_range"),
                "summary": item.get("summary"),
                "power_facts": item.get("power_facts", []),
                "visible_items": item.get("visible_items", []),
                "abilities_used": item.get("abilities_used", []),
                "character_facts": item.get("character_facts", []),
                "tags": item.get("tags", []),
            }
        )
    serialized = json.dumps(focused_cards, ensure_ascii=False, indent=2)
    prompt = f"""
你是小说力量体系设定编辑器。请只根据下面的章节事实卡，提炼该作品的正式力量体系。

要求：
1. 只基于事实卡，不要编造。
2. 必须优先提炼原著中的正式体系名称、境界/序列顺序、常见武器、资源、晋升条件、风险和规则。
3. 如果事实卡显示这是“序列/魔药/非凡者”体系，就按该体系输出；如果是“炼气/筑基/金丹/元婴”体系，就按修仙境界输出。
4. 如果信息不完整，也要尽量给出最接近原著的正式层级，不要输出“中层战力/高层战力”这类泛化词。
5. 输出严格 JSON，只返回 power_system 对象。

返回 JSON：
{{
  "power_system": {{
    "system_name": "",
    "overview": "该体系概述，400-900字",
    "realms": [
      {{
        "name": "",
        "description": "",
        "advancement_requirements": ["..."],
        "common_representatives": ["..."],
        "combat_expectation": "",
        "social_status": "",
        "signature_items": ["..."]
      }}
    ],
    "realm_order": ["..."],
    "realm_aliases": {{}},
    "advancement_signals": ["..."],
    "common_weapons": ["..."],
    "special_resources": ["..."],
    "resource_types": ["..."],
    "allowed_common_weapons_by_realm": {{}},
    "risk_notes": ["..."],
    "system_rules": ["..."],
    "cross_world_adapter": ["..."]
  }}
}}

小说：{title}
章节事实卡：
{serialized}
""".strip()
    return await _generate_json(prompt, POWER_SYNTHESIS_FALLBACK)

def _build_event_templates_v2(payload: dict[str, Any], timeline: List[TimelineEvent], power_system: PowerSystemSpec) -> List[EventTemplate]:
    events = _build_event_templates(payload, timeline, power_system)
    raw_data = payload.get("event_templates", []) if isinstance(payload.get("event_templates"), list) else []
    for event in events:
        raw = next((item for item in raw_data if isinstance(item, dict) and _safe_str(item.get("name"), 120) == event.name), {})
        event.entry_scene = _safe_str(raw.get("entry_scene"), 260)
        event.immediate_goal = _safe_str(raw.get("immediate_goal"), 220)
        event.survival_goal = _safe_str(raw.get("survival_goal"), 220)
        event.failure_conditions = _safe_list(raw.get("failure_conditions"), 8)
        event.spawn_npcs = _safe_list(raw.get("spawn_npcs"), 8)
        event.unlockable_npcs = _safe_list(raw.get("unlockable_npcs"), 8)
        event.public_channel_seed = _safe_list(raw.get("public_channel_seed"), 8)
        event.suggested_opening_actions = _safe_list(raw.get("suggested_opening_actions"), 6)
        event.allowed_actions = _safe_list(raw.get("allowed_actions"), 10)
        event.terminal_conditions = _safe_list(raw.get("terminal_conditions"), 8)
        phase_items = raw.get("phase_plan", []) if isinstance(raw.get("phase_plan"), list) else []
        event.phase_plan = []
        for phase in phase_items:
            if not isinstance(phase, dict):
                continue
            event.phase_plan.append(
                EventPhase(
                    phase=_safe_str(phase.get("phase"), 40),
                    summary=_safe_str(phase.get("summary"), 180),
                    objectives=_safe_list(phase.get("objectives"), 6),
                    danger_signals=_safe_list(phase.get("danger_signals"), 6),
                )
            )
    return events

def _build_game_nodes(payload: dict[str, Any], event_templates: List[EventTemplate], characters: List[CharacterCard]) -> List[GameNode]:
    raw_nodes = payload.get("game_nodes", []) if isinstance(payload.get("game_nodes"), list) else []
    event_lookup = {item.event_id: item for item in event_templates}
    event_name_lookup = {item.name: item for item in event_templates}
    character_names = {item.name for item in characters}
    nodes: List[GameNode] = []
    for index, raw in enumerate(raw_nodes, start=1):
        if not isinstance(raw, dict):
            continue
        event_id = _safe_str(raw.get("event_id"), 80)
        event = event_lookup.get(event_id) or event_name_lookup.get(event_id)
        resolved_event_id = event.event_id if event else event_id or f"event-{index}"
        title = _safe_str(raw.get("title"), 120) or (event.name if event else f"节点{index}")
        active_npcs = [name for name in _safe_list(raw.get("active_npcs"), 8) if name in character_names]
        unlockable_npcs = [name for name in _safe_list(raw.get("unlockable_npcs"), 8) if name in character_names]
        private_chat_candidates = [name for name in _safe_list(raw.get("private_chat_candidates"), 8) if name in character_names]
        nodes.append(
            GameNode(
                node_id=f"node-{index}",
                event_id=resolved_event_id,
                phase=_safe_str(raw.get("phase"), 40) or "opening",
                title=title,
                scene_brief=_safe_str(raw.get("scene_brief"), 260) or (event.entry_scene if event else ""),
                player_objective=_safe_str(raw.get("player_objective"), 220) or (event.immediate_goal if event else ""),
                survival_goal=_safe_str(raw.get("survival_goal"), 220) or (event.survival_goal if event else ""),
                allowed_actions=_safe_list(raw.get("allowed_actions"), 10) or (event.allowed_actions if event else []),
                recommended_actions=_safe_list(raw.get("recommended_actions"), 8) or (event.suggested_opening_actions if event else []),
                active_npcs=active_npcs or (event.spawn_npcs if event else []),
                unlockable_npcs=unlockable_npcs or (event.unlockable_npcs if event else []),
                public_channel_context=_safe_list(raw.get("public_channel_context"), 8) or (event.public_channel_seed if event else []),
                private_chat_candidates=private_chat_candidates or active_npcs[:3],
                danger_level=_safe_str(raw.get("danger_level"), 20) or "medium",
                failure_conditions=_safe_list(raw.get("failure_conditions"), 8) or (event.failure_conditions if event else []),
                terminal_conditions=_safe_list(raw.get("terminal_conditions"), 8) or (event.terminal_conditions if event else []),
                next_node_candidates=_safe_list(raw.get("next_node_candidates"), 8),
                rag_queries=_safe_list(raw.get("rag_queries"), 8) or [title, resolved_event_id],
            )
        )
    if nodes:
        return nodes

    generated: List[GameNode] = []
    for index, event in enumerate(event_templates[:8], start=1):
        generated.append(
            GameNode(
                node_id=f"node-{index}",
                event_id=event.event_id,
                phase="opening",
                title=event.name,
                scene_brief=event.entry_scene or event.summary,
                player_objective=event.immediate_goal or event.summary,
                survival_goal=event.survival_goal or "活到该段剧情结束。",
                allowed_actions=event.allowed_actions or ["调查", "社交", "移动", "潜伏", "撤离"],
                recommended_actions=event.suggested_opening_actions or ["先确认局势", "接触关键人物", "调查现场"],
                active_npcs=event.spawn_npcs or event.involved_characters[:4],
                unlockable_npcs=event.unlockable_npcs,
                public_channel_context=event.public_channel_seed,
                private_chat_candidates=(event.spawn_npcs or event.involved_characters[:4])[:3],
                danger_level="medium",
                failure_conditions=event.failure_conditions,
                terminal_conditions=event.terminal_conditions,
                next_node_candidates=[],
                rag_queries=[event.name] + event.related_locations[:2] + event.involved_characters[:2],
            )
        )
    return generated

def _build_power_spec_v2(payload: dict[str, Any]) -> PowerSystemSpec:
    power_data = payload.get("power_system", {}) if isinstance(payload.get("power_system"), dict) else {}
    spec = _build_power_spec(payload)

    raw_realms = power_data.get("realms", []) if isinstance(power_data.get("realms"), list) else []
    if raw_realms and spec.realms:
        for index, realm in enumerate(spec.realms):
            if index >= len(raw_realms) or not isinstance(raw_realms[index], dict):
                continue
            raw = raw_realms[index]
            realm.combat_expectation = _safe_str(raw.get("combat_expectation"), 160)
            realm.social_status = _safe_str(raw.get("social_status"), 120)
            realm.signature_items = _safe_list(raw.get("signature_items"), 8)
            realm.path_name = _safe_str(raw.get("path_name"), 80)
            realm.profession_tags = _safe_list(raw.get("profession_tags"), 8)

    spec.realm_order = _safe_list(power_data.get("realm_order"), 20) or [realm.name for realm in spec.realms if realm.name]
    spec.realm_explanations = {
        str(key): _safe_str(value, 240)
        for key, value in (power_data.get("realm_explanations", {}) if isinstance(power_data.get("realm_explanations"), dict) else {}).items()
        if _safe_str(value, 240)
    }
    spec.realm_aliases = {
        str(key): _safe_list(value, 10)
        for key, value in (power_data.get("realm_aliases", {}) if isinstance(power_data.get("realm_aliases"), dict) else {}).items()
    }
    spec.advancement_signals = _safe_list(power_data.get("advancement_signals"), 12)
    spec.common_weapons = _safe_list(power_data.get("common_weapons"), 12)
    spec.special_resources = _safe_list(power_data.get("special_resources"), 12)
    spec.resource_types = _safe_list(power_data.get("resource_types"), 12)
    spec.allowed_common_weapons_by_realm = {
        str(key): _safe_list(value, 10)
        for key, value in (power_data.get("allowed_common_weapons_by_realm", {}) if isinstance(power_data.get("allowed_common_weapons_by_realm"), dict) else {}).items()
    }
    spec.risk_notes = _safe_list(power_data.get("risk_notes"), 12)
    spec.system_rules = _safe_list(power_data.get("system_rules"), 12)
    spec.cross_world_adapter = _safe_list(power_data.get("cross_world_adapter"), 12)

    raw_paths = power_data.get("paths", []) if isinstance(power_data.get("paths"), list) else []
    parsed_paths: List[PowerPathSpec] = []
    for raw in raw_paths:
        if not isinstance(raw, dict):
            continue
        name = _safe_str(raw.get("name"), 80)
        if not name:
            continue
        parsed_paths.append(
            PowerPathSpec(
                name=name,
                alias=_safe_list(raw.get("alias"), 8),
                overview=_safe_str(raw.get("overview"), 240),
                core_professions=_safe_list(raw.get("core_professions"), 10),
                realm_order=_safe_list(raw.get("realm_order"), 20),
                realm_explanations={
                    str(key): _safe_str(value, 240)
                    for key, value in (raw.get("realm_explanations", {}) if isinstance(raw.get("realm_explanations"), dict) else {}).items()
                    if _safe_str(value, 240)
                },
                signature_abilities=_safe_list(raw.get("signature_abilities"), 10),
                risk_notes=_safe_list(raw.get("risk_notes"), 10),
                signature_items=_safe_list(raw.get("signature_items"), 10),
            )
        )
    spec.paths = parsed_paths

    chunk_power_facts: list[str] = []
    chunk_visible_items: list[str] = []
    for item in payload.get("_chunk_summaries", []):
        if not isinstance(item, dict):
            continue
        chunk_power_facts.extend(_safe_list(item.get("power_facts"), 12))
        chunk_visible_items.extend(_safe_list(item.get("visible_items"), 12))

    character_levels: list[str] = []
    raw_characters = payload.get("characters", []) if isinstance(payload.get("characters"), list) else []
    for item in raw_characters:
        if not isinstance(item, dict):
            continue
        for key in ("canonical_power", "level"):
            value = _safe_str(item.get(key), 80)
            if value:
                character_levels.append(value)

    power_text = "\n".join(
        [
            spec.system_name,
            spec.overview,
            "\n".join(spec.realm_order),
            "\n".join(spec.realm_explanations.values()),
            "\n".join(spec.system_rules),
            "\n".join(spec.special_resources),
            "\n".join(spec.common_weapons),
            "\n".join(chunk_power_facts),
            "\n".join(character_levels),
            "\n".join(chunk_visible_items),
            "\n".join(path.name + " " + " ".join(path.core_professions) + " " + " ".join(path.realm_order) for path in spec.paths),
        ]
    )
    extracted = _extract_power_keywords_from_text(power_text)

    if not spec.system_name:
        if any("序列" in item for item in character_levels + chunk_power_facts):
            spec.system_name = "序列魔药体系"
        elif spec.paths:
            spec.system_name = f"{spec.paths[0].name}等多路径体系"
        elif extracted["realms"]:
            spec.system_name = "修行境界体系"

    if not spec.overview:
        overview_parts = chunk_power_facts[:4] or character_levels[:3]
        if overview_parts:
            spec.overview = _safe_str("；".join(overview_parts), 1200)

    if not spec.realm_order:
        inferred_order: list[str] = []
        for item in character_levels + chunk_power_facts:
            terms = _extract_power_keywords_from_text(item).get("realms", [])
            for term in terms:
                normalized = term.replace(" ", "")
                if normalized not in inferred_order:
                    inferred_order.append(normalized)
        if not inferred_order:
            inferred_order = extracted["realms"]
        spec.realm_order = inferred_order[:20]

    if not spec.realms and spec.realm_order:
        spec.realms = [
            RealmLevel(
                rank=index + 1,
                name=name,
                description=spec.realm_explanations.get(name, "由分块力量事实自动回填"),
                path_name=" / ".join(path.name for path in spec.paths if name in path.realm_order)[:80],
            )
            for index, name in enumerate(spec.realm_order[:12])
        ]

    if not spec.common_weapons:
        merged_weapons = extracted["weapons"] + chunk_visible_items
        spec.common_weapons = _safe_list(merged_weapons, 12)

    if not spec.special_resources:
        spec.special_resources = _safe_list(extracted["resources"] + chunk_power_facts, 12)

    if not spec.resource_types:
        spec.resource_types = _safe_list(extracted["resources"], 12)

    if not spec.system_rules:
        spec.system_rules = _safe_list(chunk_power_facts, 12)

    if spec.realm_order and not spec.allowed_common_weapons_by_realm and spec.common_weapons:
        fallback_weapons = spec.common_weapons[:4]
        spec.allowed_common_weapons_by_realm = {
            realm_name: fallback_weapons
            for realm_name in spec.realm_order[: min(4, len(spec.realm_order))]
        }

    if spec.paths and not spec.realm_explanations:
        for path in spec.paths:
            for realm_name, description in path.realm_explanations.items():
                if realm_name not in spec.realm_explanations and description:
                    spec.realm_explanations[realm_name] = description

    return spec

def build_novel_knowledge_from_payload_v2(
    novel_id: str,
    title: str,
    condensed: CondensedArtifact,
    synthesis_payload: dict[str, Any],
    *,
    source_path: str = "",
    original_text: str = "",
) -> NovelKnowledge:
    chunk_summary_dicts = [item.model_dump() for item in condensed.chunk_summaries]
    synthesis_payload["_chunk_summaries"] = chunk_summary_dicts
    original_text = _ensure_chunk_raw_excerpts(condensed.chunk_summaries, source_path=source_path, original_text=original_text)

    world = _build_world_spec(synthesis_payload, condensed)
    power_system = _build_power_spec_v2(synthesis_payload)
    timeline = _build_timeline(synthesis_payload)
    characters = _build_characters_v2(synthesis_payload)
    factions = _build_factions(synthesis_payload)
    locations = _build_locations(synthesis_payload)
    event_templates = _build_event_templates_v2(synthesis_payload, timeline, power_system)
    game_nodes = _build_game_nodes(synthesis_payload, event_templates, characters)
    rag_chunks = _build_rag_chunks_v2(condensed.chunk_summaries, characters, factions, locations, event_templates)

    original_word_count = _token_count(original_text) if original_text else 0
    condensed_word_count = _token_count(condensed.condensed_text)
    compression_ratio = round((condensed_word_count / original_word_count), 4) if original_word_count else 0.0

    condensed.synopsis = _safe_str(synthesis_payload.get("synopsis"), 1200) or condensed.synopsis
    condensed.background_digest = _safe_str(synthesis_payload.get("background_digest"), 2400) or condensed.background_digest
    condensed.narrative_digest = _safe_str(synthesis_payload.get("narrative_digest"), 2400) or condensed.narrative_digest
    condensed.salient_terms = _safe_list(synthesis_payload.get("salient_terms"), 80) or condensed.salient_terms

    return NovelKnowledge(
        novel_id=novel_id,
        title=title,
        source=SourceMetadata(
            source_path=source_path,
            original_word_count=original_word_count,
            condensed_word_count=condensed_word_count,
            compression_ratio=compression_ratio,
            generated_at=datetime.now().isoformat(timespec="seconds"),
            chapter_count=len(condensed.chapters),
            chunk_count=len(condensed.chunk_summaries),
            preprocessing_mode="chapter_fact_event_game_v2",
        ),
        condensed=condensed,
        world=world,
        power_system=power_system,
        timeline=timeline,
        characters=characters,
        factions=factions,
        locations=locations,
        event_templates=event_templates,
        game_nodes=game_nodes,
        rag_chunks=rag_chunks,
    )

async def summarize_chunk_async(title: str, bundle: ChunkBundle) -> ChunkKnowledgeSummary:
    return await summarize_chunk_async_v2(title, bundle)

def summarize_chunks_threaded(
    title: str,
    bundles: Sequence[ChunkBundle],
    *,
    max_workers: int = DEFAULT_SUMMARY_WORKERS,
    progress_callback: ProgressCallback | None = None,
    chunk_persist_callback: ChunkPersistCallback | None = None,
) -> List[ChunkKnowledgeSummary]:
    return summarize_chunks_threaded_v2(
        title,
        bundles,
        max_workers=max_workers,
        progress_callback=progress_callback,
        chunk_persist_callback=chunk_persist_callback,
    )

def synthesize_global_knowledge_sync(
    title: str,
    chunk_summaries: Sequence[ChunkKnowledgeSummary],
    progress_callback: ProgressCallback | None = None,
) -> dict[str, Any]:
    chunk_payloads = [item.model_dump() for item in chunk_summaries]
    if progress_callback:
        progress_callback({"stage": "global-synthesis", "done": 0, "total": 3, "message": "开始汇总全书知识结构"})
    payload = asyncio.run(_synthesize_global_knowledge_v2(title, chunk_payloads))
    if progress_callback:
        progress_callback({"stage": "global-synthesis", "done": 1, "total": 3, "message": "全书结构已生成，正在补全世界背景"})
    world_payload = asyncio.run(_synthesize_world_background_v3(title, chunk_payloads))
    if progress_callback:
        progress_callback({"stage": "global-synthesis", "done": 2, "total": 3, "message": "世界背景已生成，正在补全力量体系"})
    power_payload = asyncio.run(_synthesize_power_system_v3(title, chunk_payloads))
    if isinstance(world_payload.get("world"), dict):
        merged_world = dict(payload.get("world", {}) if isinstance(payload.get("world"), dict) else {})
        merged_world.update(world_payload["world"])
        payload["world"] = merged_world
    if isinstance(power_payload.get("power_system"), dict):
        merged_power = dict(payload.get("power_system", {}) if isinstance(payload.get("power_system"), dict) else {})
        merged_power.update(power_payload["power_system"])
        payload["power_system"] = merged_power
    if progress_callback:
        progress_callback({"stage": "global-synthesis", "done": 3, "total": 3, "message": "全书知识结构汇总完成"})
    return payload

def _normalize_character_name_v2(name: str, fallback: str = "") -> str:
    text = _safe_str(name, 80).strip()
    if not text:
        return fallback
    text = re.sub(r"^[\"'“”‘’【\[\(]+|[\"'“”‘’】\]\)]+$", "", text).strip()
    if re.fullmatch(r"[\u4e00-\u9fff]{2,4}", text):
        return text
    chinese_match = re.search(r"([\u4e00-\u9fff]{2,4})(?=(是|为|乃|任|担任|来自|出身|在|与|和|，|。|；|：|\s|$))", text)
    if chinese_match:
        return chinese_match.group(1)
    western_match = re.search(r"([A-Z][A-Za-z]+(?:[·' -][A-Z][A-Za-z]+){0,3})", text)
    if western_match:
        return western_match.group(1).strip()
    return text[:16] if text else fallback

def _extract_character_name_and_identity_v2(text: str, index: int) -> tuple[str, str]:
    clean = _shorten(text, 240)
    fallback_name = f"角色{index}"
    name = _normalize_character_name_v2(clean, fallback_name)
    identity = clean
    if name and clean.startswith(name):
        identity = clean[len(name):].lstrip("，,:：；; ")
    if identity.startswith(("是", "为", "乃", "任", "担任")):
        identity = identity[1:].lstrip("，,:：；; ")
    if not identity:
        identity = clean
    return name, identity

def _infer_level_hint_v2(text: str) -> str:
    haystack = _safe_str(text, 400)
    seq = re.search(r"(序列\s*[0-9]+)", haystack)
    if seq:
        return seq.group(1).replace(" ", "")
    realm_patterns = [
        r"(炼气|筑基|结丹|金丹|元婴|化神|炼虚|合体|大乘|渡劫)",
        r"(后天|先天|宗师|大宗师|天人)",
        r"(观众|占卜家|学徒|偷盗者|律师|猎人|刺客|囚犯|水手|阅读者)",
    ]
    for pattern in realm_patterns:
        matched = re.search(pattern, haystack)
        if matched:
            return matched.group(1)
    return ""

def _build_characters_v2(payload: dict[str, Any]) -> List[CharacterCard]:
    base_characters = _build_characters(payload)
    merged: dict[str, CharacterCard] = {}

    def _upsert(card: CharacterCard) -> None:
        normalized_name = _normalize_character_name_v2(card.name, card.name)
        original_name = card.name
        card.name = normalized_name
        aliases = []
        for alias in ([original_name] if original_name and original_name != normalized_name else []) + list(card.aliases):
            cleaned = _normalize_character_name_v2(alias, alias).strip()
            if cleaned and cleaned != normalized_name and cleaned not in aliases:
                aliases.append(cleaned)
        card.aliases = aliases[:8]
        joined = " ".join(
            part for part in [
                card.identity,
                card.detailed_background,
                card.current_status,
                card.public_image,
                card.first_impression,
                " ".join(card.hidden_traits),
            ] if part
        )
        inferred_level = _infer_level_hint_v2(" ".join([card.canonical_power, card.level, joined]))
        if not card.canonical_power:
            card.canonical_power = inferred_level or card.level
        if not card.level:
            card.level = card.canonical_power or inferred_level
        if not card.detailed_background:
            card.detailed_background = _shorten("；".join(part for part in [card.identity, card.public_image, card.first_impression] if part), 260)
        if normalized_name not in merged:
            merged[normalized_name] = card
            return
        existing = merged[normalized_name]
        existing.aliases = list(dict.fromkeys(existing.aliases + card.aliases))[:8]
        for field_name in ("identity", "faction", "level", "canonical_power", "detailed_background", "current_status", "role", "personality", "speech_style", "public_chat_style", "private_chat_style", "first_impression", "public_image"):
            if not getattr(existing, field_name) and getattr(card, field_name):
                setattr(existing, field_name, getattr(card, field_name))
        existing.goals = list(dict.fromkeys(existing.goals + card.goals))[:8]
        existing.hidden_traits = list(dict.fromkeys(existing.hidden_traits + card.hidden_traits))[:8]
        existing.signature_items = list(dict.fromkeys(existing.signature_items + card.signature_items))[:8]
        existing.knowledge_scope = list(dict.fromkeys(existing.knowledge_scope + card.knowledge_scope))[:10]
        existing.secret_knowledge = list(dict.fromkeys(existing.secret_knowledge + card.secret_knowledge))[:8]

    for card in base_characters:
        _upsert(card)

    if merged:
        return list(merged.values())[:24]

    fallback_lines: List[str] = []
    for chunk in payload.get("_chunk_summaries", []):
        if isinstance(chunk, dict):
            fallback_lines.extend(_safe_list(chunk.get("character_facts"), 20))
            fallback_lines.extend(_safe_list(chunk.get("active_characters"), 12))
    for index, line in enumerate(fallback_lines[:24], start=1):
        name, identity = _extract_character_name_and_identity_v2(line, index)
        _upsert(
            CharacterCard(
                name=name,
                identity=identity,
                detailed_background=_shorten(line, 220),
                role="关键角色",
                first_impression=_shorten(line, 120),
                canonical_power=_infer_level_hint_v2(line),
                level=_infer_level_hint_v2(line),
            )
        )
    return list(merged.values())[:24]

def _build_rag_chunks_v2(
    chunk_summaries: Sequence[ChunkKnowledgeSummary],
    characters: List[CharacterCard],
    factions: List[FactionCard],
    locations: List[LocationCard],
    events: List[EventTemplate],
) -> List[RagChunk]:
    character_alias_map: dict[str, str] = {}
    for character in characters:
        if character.name:
            character_alias_map[character.name] = character.name
        for alias in character.aliases:
            if alias:
                character_alias_map[alias] = character.name
    faction_names = {item.name for item in factions}
    location_names = {item.name for item in locations}
    event_names = {item.name for item in events}
    rag_chunks: List[RagChunk] = []
    for item in chunk_summaries:
        text_parts = [
            item.summary,
            item.story_progress,
            *item.world_facts,
            *item.history_facts,
            *item.power_facts,
            *item.faction_facts,
            *item.location_facts,
            *item.character_facts,
            *item.key_events,
            *item.public_facts,
            *item.hidden_facts,
            *item.active_characters,
            *item.present_locations,
            *item.visible_items,
            *item.public_channel_hooks,
            *item.private_channel_hooks,
        ]
        text = "\n".join(part for part in text_parts if part)
        character_refs: List[str] = []
        for alias, canonical in character_alias_map.items():
            if alias and alias in text and canonical not in character_refs:
                character_refs.append(canonical)
        faction_refs = [name for name in faction_names if name in text][:6]
        location_refs = [name for name in location_names if name in text][:6]
        event_refs = [name for name in event_names if name in text][:6]
        canonical_entities = list(dict.fromkeys(character_refs + faction_refs + location_refs + event_refs))[:16]
        rag_chunks.append(
            RagChunk(
                chunk_id=item.chunk_id,
                text=text,
                raw_excerpt=item.raw_text_excerpt,
                tags=item.tags[:12],
                character_refs=character_refs[:8],
                faction_refs=faction_refs,
                location_refs=location_refs,
                event_refs=event_refs,
                canonical_entities=canonical_entities,
                chapter_range=item.chapter_range,
                chapter_ids=item.chapter_ids,
                source_start_offset=item.source_start_offset,
                source_end_offset=item.source_end_offset,
        visibility=_normalize_visibility(item.visibility),
                usable_for=item.usable_for or ["opening", "npc_public", "npc_private", "action_validation"],
                source_type=item.source_type or "narrative",
                style_weight=2 if item.style_notes else 1,
            )
        )
    return rag_chunks

def _canonical_story_stage_value(stage: str) -> str:
    lowered = _normalize_text(stage).lower()
    if lowered in {"early", "opening", "begin", "前期", "开端", "初期"}:
        return "early"
    if lowered in {"late", "ending", "final", "后期", "终局", "结局"}:
        return "late"
    return "mid"

def _infer_world_genre(payload: dict[str, Any], condensed: CondensedArtifact) -> str:
    world_data = payload.get("world", {}) if isinstance(payload.get("world"), dict) else {}
    explicit = _safe_str(world_data.get("genre"), 80)
    if explicit:
        return explicit
    text = "\n".join(
        [
            condensed.synopsis,
            condensed.background_digest,
            condensed.narrative_digest,
            _safe_str(world_data.get("setting"), 200),
            _safe_str(payload.get("background_digest"), 200),
        ]
    )
    checks = [
        ("克苏鲁/蒸汽奇幻", ["蒸汽", "教会", "序列", "非凡", "占卜", "污染"]),
        ("修仙玄幻", ["灵气", "宗门", "金丹", "元婴", "秘境", "灵石"]),
        ("都市异能", ["都市", "公司", "异能", "组织", "警方"]),
        ("武侠江湖", ["江湖", "门派", "内力", "掌门", "帮派"]),
        ("无限流", ["主神", "穿越", "副本", "轮回", "任务"]),
    ]
    for label, keywords in checks:
        if sum(1 for item in keywords if item in text) >= 2:
            return label
    return "网络小说世界"

def _infer_world_era(payload: dict[str, Any], condensed: CondensedArtifact) -> str:
    world_data = payload.get("world", {}) if isinstance(payload.get("world"), dict) else {}
    explicit = _safe_str(world_data.get("era"), 80)
    if explicit:
        return explicit
    text = "\n".join([condensed.background_digest, condensed.narrative_digest, _safe_str(world_data.get("setting"), 160)])
    if any(item in text for item in ["蒸汽", "煤气", "教会", "报社", "贝克兰德"]):
        return "近代蒸汽时代"
    if any(item in text for item in ["宗门", "王朝", "仙门", "大荒", "皇朝"]):
        return "古代超凡时代"
    if any(item in text for item in ["都市", "校园", "互联网", "公司", "现代"]):
        return "现代社会"
    return "原著主线时代"

def _infer_naming_style(characters: List[CharacterCard]) -> str:
    names = [item.name for item in characters if item.name][:12]
    if not names:
        return "遵循原著角色命名风格"
    english_like = sum(1 for name in names if re.search(r"[A-Za-z·]", name))
    chinese_like = sum(1 for name in names if re.search(r"[\u4e00-\u9fff]", name))
    if english_like and chinese_like:
        return "中西混合命名，保留原著常见别名与尊称"
    if english_like:
        return "偏西式或译名风格，允许姓氏与名之间使用分隔"
    if chinese_like:
        return "偏中文姓名与称号风格，适合门派、朝廷、江湖体系"
    return "遵循原著角色命名风格"

def _chunk_lookup_from_payload(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    lookup: dict[str, dict[str, Any]] = {}
    for item in payload.get("_chunk_summaries", []):
        if isinstance(item, dict) and item.get("chunk_id"):
            lookup[str(item["chunk_id"])] = item
    return lookup

def _event_chunk_score(raw_event: dict[str, Any], chunk: dict[str, Any], stage: str) -> int:
    score = 0
    chunk_text = "\n".join(
        [
            _safe_str(chunk.get("summary"), 400),
            _safe_str(chunk.get("story_progress"), 300),
            "\n".join(_safe_list(chunk.get("key_events"), 8)),
            "\n".join(_safe_list(chunk.get("active_characters"), 8)),
            "\n".join(_safe_list(chunk.get("present_locations"), 6)),
        ]
    )
    name = _safe_str(raw_event.get("name"), 120)
    if name and name in chunk_text:
        score += 8
    for character in _safe_list(raw_event.get("involved_characters"), 8):
        if character and character in chunk_text:
            score += 3
    for location in _safe_list(raw_event.get("related_locations"), 6):
        if location and location in chunk_text:
            score += 2
    if _canonical_story_stage_value(_safe_str(raw_event.get("stage"), 40) or stage) == stage:
        score += 3
    score += len(_safe_list(raw_event.get("stakes"), 6))
    return score

def _resolve_event_chunk_refs(raw_event: dict[str, Any], payload: dict[str, Any], stage: str) -> tuple[List[str], str]:
    chunk_lookup = _chunk_lookup_from_payload(payload)
    if not chunk_lookup:
        return [], ""
    scored: List[tuple[int, dict[str, Any]]] = []
    for chunk in chunk_lookup.values():
        score = _event_chunk_score(raw_event, chunk, stage)
        if score > 0:
            scored.append((score, chunk))
    scored.sort(key=lambda item: item[0], reverse=True)
    selected = [item[1] for item in scored[:3]]
    chunk_ids = [str(item.get("chunk_id")) for item in selected if item.get("chunk_id")]
    chapter_range = _safe_str(selected[0].get("chapter_range"), 120) if selected else ""
    return chunk_ids, chapter_range

def _select_realm_for_stage(power_system: PowerSystemSpec, stage: str) -> str:
    ordered = [item for item in power_system.realm_order if item] or [realm.name for realm in power_system.realms if realm.name]
    if not ordered:
        return "未知境界"
    canonical_stage = _canonical_story_stage_value(stage)
    if canonical_stage == "early":
        return ordered[min(len(ordered) - 1, max(0, len(ordered) // 3))]
    if canonical_stage == "late":
        return ordered[min(len(ordered) - 1, max(0, (len(ordered) * 2) // 3))]
    return ordered[min(len(ordered) - 1, max(0, len(ordered) // 2))]

def _normalize_recommended_power(power_system: PowerSystemSpec, stage: str, current: str) -> str:
    cleaned = _safe_str(current, 120)
    if cleaned and cleaned not in {"中层战力", "高层战力", "低层战力", "中高层战力"}:
        return cleaned
    return _select_realm_for_stage(power_system, stage)

def _estimate_event_importance(raw: dict[str, Any], event: EventTemplate, chunk_ids: List[str]) -> int:
    score = 35
    score += min(20, len(event.involved_characters) * 3)
    score += min(12, len(event.stakes) * 2)
    score += min(8, len(event.phase_plan) * 2)
    score += min(9, len(chunk_ids) * 3)
    if event.canonical_outcome:
        score += 8
    if event.stage == "late":
        score += 6
    elif event.stage == "mid":
        score += 4
    explicit = raw.get("importance_score")
    if isinstance(explicit, int):
        score = max(score, explicit)
    return max(1, min(100, score))

def _build_world_spec_v3(payload: dict[str, Any], condensed: CondensedArtifact, characters: List[CharacterCard]) -> WorldSpec:
    world = _build_world_spec(payload, condensed)
    world.genre = _infer_world_genre(payload, condensed)
    world.era = _infer_world_era(payload, condensed)
    world.narrative_drive = _safe_str((payload.get("world", {}) or {}).get("narrative_drive"), 160) or _safe_str(world.story_overview, 160)
    world.naming_style = _safe_str((payload.get("world", {}) or {}).get("naming_style"), 120) or _infer_naming_style(characters)
    return world

def _build_event_templates_v3(payload: dict[str, Any], timeline: List[TimelineEvent], power_system: PowerSystemSpec) -> List[EventTemplate]:
    events = _build_event_templates_v2(payload, timeline, power_system)
    raw_data = payload.get("event_templates", []) if isinstance(payload.get("event_templates"), list) else []
    raw_by_name = {
        _safe_str(item.get("name"), 120): item
        for item in raw_data
        if isinstance(item, dict) and _safe_str(item.get("name"), 120)
    }
    for event in events:
        raw = raw_by_name.get(event.name, {})
        event.stage = _canonical_story_stage_value(event.stage)
        chunk_ids, chapter_range = _resolve_event_chunk_refs(raw if isinstance(raw, dict) else {}, payload, event.stage)
        if isinstance(raw, dict):
            event.source_chunk_ids = _safe_list(raw.get("source_chunk_ids"), 4) or chunk_ids
            event.chapter_range = _safe_str(raw.get("chapter_range"), 120) or chapter_range
        else:
            event.source_chunk_ids = chunk_ids
            event.chapter_range = chapter_range
        event.recommended_power = _normalize_recommended_power(power_system, event.stage, event.recommended_power)
        event.importance_score = _estimate_event_importance(raw if isinstance(raw, dict) else {}, event, event.source_chunk_ids)
    events.sort(key=lambda item: (item.importance_score, len(item.involved_characters), len(item.source_chunk_ids)), reverse=True)
    return events[:12]

def _build_game_nodes_v3(payload: dict[str, Any], event_templates: List[EventTemplate], characters: List[CharacterCard]) -> List[GameNode]:
    nodes = _build_game_nodes(payload, event_templates, characters)
    event_lookup = {item.event_id: item for item in event_templates}
    raw_nodes = payload.get("game_nodes", []) if isinstance(payload.get("game_nodes"), list) else []
    raw_by_key = {}
    for raw in raw_nodes:
        if isinstance(raw, dict):
            key = (_safe_str(raw.get("event_id"), 80), _safe_str(raw.get("phase"), 40), _safe_str(raw.get("title"), 120))
            raw_by_key[key] = raw
    for node in nodes:
        event = event_lookup.get(node.event_id)
        raw = raw_by_key.get((node.event_id, node.phase, node.title), {})
        node.story_stage = _canonical_story_stage_value(_safe_str(raw.get("story_stage"), 40) or (event.stage if event else node.phase))
        node.chapter_range = _safe_str(raw.get("chapter_range"), 120) or (event.chapter_range if event else "")
        node.source_chunk_ids = _safe_list(raw.get("source_chunk_ids"), 4) or (event.source_chunk_ids if event else [])
        base_score = event.importance_score if event else 50
        explicit_score = raw.get("importance_score") if isinstance(raw, dict) else None
        node.importance_score = max(1, min(100, int(explicit_score if isinstance(explicit_score, int) else base_score)))
        explicit_weight = raw.get("entry_weight") if isinstance(raw, dict) else None
        node.entry_weight = max(1, int(explicit_weight if isinstance(explicit_weight, int) else max(1, node.importance_score // 20)))
        if event and not node.public_channel_context:
            node.public_channel_context = event.public_channel_seed[:]
        if event and not node.recommended_actions:
            node.recommended_actions = event.suggested_opening_actions[:]
        if event and not node.active_npcs:
            node.active_npcs = event.spawn_npcs[:]
        if event and not node.failure_conditions:
            node.failure_conditions = event.failure_conditions[:]
        if event and not node.terminal_conditions:
            node.terminal_conditions = event.terminal_conditions[:]
    if nodes:
        nodes.sort(key=lambda item: (item.importance_score, item.entry_weight, len(item.active_npcs)), reverse=True)
        return nodes[:24]

    synthesized: List[GameNode] = []
    for index, event in enumerate(event_templates, start=1):
        synthesized.append(
            GameNode(
                node_id=f"node-{index}",
                event_id=event.event_id,
                phase="opening",
                story_stage=event.stage,
                title=event.name,
                scene_brief=event.entry_scene or event.summary,
                player_objective=event.immediate_goal or event.summary,
                survival_goal=event.survival_goal or event.canonical_outcome or event.summary,
                chapter_range=event.chapter_range,
                source_chunk_ids=event.source_chunk_ids[:],
                importance_score=event.importance_score,
                entry_weight=max(1, event.importance_score // 20),
                allowed_actions=event.allowed_actions[:],
                recommended_actions=event.suggested_opening_actions[:],
                active_npcs=event.spawn_npcs[:] or event.involved_characters[:4],
                unlockable_npcs=event.unlockable_npcs[:],
                public_channel_context=event.public_channel_seed[:],
                private_chat_candidates=(event.spawn_npcs[:] or event.involved_characters[:3]),
                danger_level="high" if event.stage == "late" else ("medium" if event.stage == "mid" else "low"),
                failure_conditions=event.failure_conditions[:],
                terminal_conditions=event.terminal_conditions[:],
                rag_queries=[part for part in [event.name, event.chapter_range, " ".join(event.involved_characters[:3])] if part],
            )
        )
    return synthesized[:24]

def build_novel_knowledge_from_payload_v3(
    novel_id: str,
    title: str,
    condensed: CondensedArtifact,
    synthesis_payload: dict[str, Any],
    *,
    source_path: str = "",
    original_text: str = "",
) -> NovelKnowledge:
    chunk_summary_dicts = [item.model_dump() for item in condensed.chunk_summaries]
    synthesis_payload["_chunk_summaries"] = chunk_summary_dicts
    original_text = _ensure_chunk_raw_excerpts(condensed.chunk_summaries, source_path=source_path, original_text=original_text)

    power_system = _build_power_spec_v2(synthesis_payload)
    timeline = _build_timeline(synthesis_payload)
    characters = _build_characters_v2(synthesis_payload)
    world = _build_world_spec_v3(synthesis_payload, condensed, characters)
    factions = _build_factions(synthesis_payload)
    locations = _build_locations(synthesis_payload)
    event_templates = _build_event_templates_v3(synthesis_payload, timeline, power_system)
    game_nodes = _build_game_nodes_v3(synthesis_payload, event_templates, characters)
    rag_chunks = _build_rag_chunks_v2(condensed.chunk_summaries, characters, factions, locations, event_templates)

    original_word_count = _token_count(original_text) if original_text else 0
    condensed_word_count = _token_count(condensed.condensed_text)
    compression_ratio = round((condensed_word_count / original_word_count), 4) if original_word_count else 0.0

    condensed.synopsis = _safe_str(synthesis_payload.get("synopsis"), 1200) or condensed.synopsis
    condensed.background_digest = _safe_str(synthesis_payload.get("background_digest"), 2400) or condensed.background_digest
    condensed.narrative_digest = _safe_str(synthesis_payload.get("narrative_digest"), 2400) or condensed.narrative_digest
    condensed.salient_terms = _safe_list(synthesis_payload.get("salient_terms"), 80) or condensed.salient_terms

    return NovelKnowledge(
        novel_id=novel_id,
        title=title,
        source=SourceMetadata(
            source_path=source_path,
            original_word_count=original_word_count,
            condensed_word_count=condensed_word_count,
            compression_ratio=compression_ratio,
            generated_at=datetime.now().isoformat(timespec="seconds"),
            chapter_count=len(condensed.chapters),
            chunk_count=len(condensed.chunk_summaries),
            preprocessing_mode="chapter_fact_event_game_v3",
        ),
        condensed=condensed,
        world=world,
        power_system=power_system,
        timeline=timeline,
        characters=characters,
        factions=factions,
        locations=locations,
        event_templates=event_templates,
        game_nodes=game_nodes,
        rag_chunks=rag_chunks,
    )

def build_novel_knowledge_from_payload(
    novel_id: str,
    title: str,
    condensed: CondensedArtifact,
    synthesis_payload: dict[str, Any],
    *,
    source_path: str = "",
    original_text: str = "",
) -> NovelKnowledge:
    return build_novel_knowledge_from_payload_v3(
        novel_id=novel_id,
        title=title,
        condensed=condensed,
        synthesis_payload=synthesis_payload,
        source_path=source_path,
        original_text=original_text,
    )

async def condense_novel_text(
    text: str,
    *,
    title: str = "",
    target_words: int = DEFAULT_TARGET_WORDS,
    chapters_per_chunk: int = DEFAULT_CHAPTERS_PER_CHUNK,
    max_chars_per_chunk: int = DEFAULT_MAX_CHARS_PER_CHUNK,
) -> CondensedArtifact:
    if not llm_client.is_ready():
        raise RuntimeError("LLM is required for chapter-based novel preprocessing, but no active provider key is configured.")
    chapters, bundles = prepare_chunk_bundles(
        text,
        chapters_per_chunk=chapters_per_chunk,
        max_chars_per_chunk=max_chars_per_chunk,
    )
    chunk_summaries = summarize_chunks_threaded_v2(title or "未命名小说", bundles)
    return build_condensed_artifact(chapters, chunk_summaries, target_words=target_words)

async def build_novel_knowledge(
    novel_id: str,
    title: str,
    condensed: CondensedArtifact,
    *,
    source_path: str = "",
    original_text: str = "",
) -> NovelKnowledge:
    synthesis_payload = await _synthesize_global_knowledge_v2(title, [item.model_dump() for item in condensed.chunk_summaries])
    return build_novel_knowledge_from_payload_v3(
        novel_id=novel_id,
        title=title,
        condensed=condensed,
        synthesis_payload=synthesis_payload,
        source_path=source_path,
        original_text=original_text,
    )

async def preprocess_novel_text(
    novel_id: str,
    title: str,
    text: str,
    target_words: int = DEFAULT_TARGET_WORDS,
    chapters_per_chunk: int = DEFAULT_CHAPTERS_PER_CHUNK,
    max_chars_per_chunk: int = DEFAULT_MAX_CHARS_PER_CHUNK,
) -> NovelKnowledge:
    condensed = await condense_novel_text(
        text,
        title=title,
        target_words=target_words,
        chapters_per_chunk=chapters_per_chunk,
        max_chars_per_chunk=max_chars_per_chunk,
    )
    return await build_novel_knowledge(
        novel_id=novel_id,
        title=title,
        condensed=condensed,
        original_text=text,
    )

async def preprocess_novel_file(
    novel_id: str,
    title: str,
    book_path: str,
    target_words: int = DEFAULT_TARGET_WORDS,
    output_path: str | None = None,
    chapters_per_chunk: int = DEFAULT_CHAPTERS_PER_CHUNK,
    max_chars_per_chunk: int = DEFAULT_MAX_CHARS_PER_CHUNK,
) -> NovelKnowledge:
    raw = read_text_with_fallback(book_path)
    condensed = await condense_novel_text(
        raw,
        title=title,
        target_words=target_words,
        chapters_per_chunk=chapters_per_chunk,
        max_chars_per_chunk=max_chars_per_chunk,
    )
    knowledge = await build_novel_knowledge(
        novel_id=novel_id,
        title=title,
        condensed=condensed,
        source_path=str(book_path),
        original_text=raw,
    )
    if output_path:
        Path(output_path).write_text(json.dumps(knowledge.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8")
    return knowledge

def preprocess_novel_text_sync(
    novel_id: str,
    title: str,
    text: str,
    target_words: int = DEFAULT_TARGET_WORDS,
    chapters_per_chunk: int = DEFAULT_CHAPTERS_PER_CHUNK,
    max_chars_per_chunk: int = DEFAULT_MAX_CHARS_PER_CHUNK,
) -> NovelKnowledge:
    return asyncio.run(
        preprocess_novel_text(
            novel_id=novel_id,
            title=title,
            text=text,
            target_words=target_words,
            chapters_per_chunk=chapters_per_chunk,
            max_chars_per_chunk=max_chars_per_chunk,
        )
    )

def preprocess_novel_file_sync(
    novel_id: str,
    title: str,
    book_path: str,
    target_words: int = DEFAULT_TARGET_WORDS,
    output_path: str | None = None,
    chapters_per_chunk: int = DEFAULT_CHAPTERS_PER_CHUNK,
    max_chars_per_chunk: int = DEFAULT_MAX_CHARS_PER_CHUNK,
) -> NovelKnowledge:
    return asyncio.run(
        preprocess_novel_file(
            novel_id=novel_id,
            title=title,
            book_path=book_path,
            target_words=target_words,
            output_path=output_path,
            chapters_per_chunk=chapters_per_chunk,
            max_chars_per_chunk=max_chars_per_chunk,
        )
    )

