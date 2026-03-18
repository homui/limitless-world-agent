from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

os.environ.setdefault("LIMITLESS_RUNTIME_STDOUT", "0")

from app.models.schemas import ChapterSlice, ChunkKnowledgeSummary, CondensedArtifact, NovelKnowledge
from app.services.knowledge_db import export_knowledge_db
from app.services.model_config import model_config_service

BASE_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BASE_DIR.parent
BOOK_DIR = REPO_ROOT / "book"
DATA_DIR = BASE_DIR / "app" / "data"
ARTIFACT_DIR = DATA_DIR / "rebuild_artifacts"
CHUNK_FALLBACK_SUMMARY = "该分块总结生成失败，请人工补充。"
CHUNK_FALLBACK_PROGRESS = "剧情推进信息缺失。"


def _normalize_novel_id(book_path: Path) -> str:
    return book_path.stem.lower().replace(" ", "_")


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _progress(event: dict) -> None:
    stage = str(event.get("stage", "") or "").strip()
    message = str(event.get("message", "") or "").strip()
    done = event.get("done")
    total = event.get("total")
    if not message:
        return
    if isinstance(done, int) and isinstance(total, int) and total > 0:
        print(f"[progress] {stage} {done}/{total} - {message}", flush=True)
    else:
        print(f"[progress] {stage} - {message}", flush=True)


def _failure_hints(exc: Exception) -> list[str]:
    text = f"{type(exc).__name__}: {exc}"
    hints: list[str] = []
    if "429" in text or "速率限制" in text or "RESOURCE_EXHAUSTED" in text or "1302" in text:
        hints.append("模型接口触发限流。降低 --max-workers，减小 --chapters-per-chunk / --max-chars-per-chunk，或等待额度恢复。")
    if "ReadTimeout" in text or "timeout" in text.lower():
        hints.append("模型请求超时。降低 chunk 大小，或换响应更快的模型。")
    if "JSONDecodeError" in text or "Expecting value" in text:
        hints.append("模型返回内容不是合法 JSON。通常是输出被截断或格式不稳定。")
    if "UnicodeDecodeError" in text:
        hints.append("小说源文件编码读取失败。需要确认 txt 编码或继续扩充解码回退。")
    if not hints:
        hints.append("请查看诊断日志，确认是接口错误、JSON 解析失败，还是 chunk 回退过多。")
    return hints


def _inspect_chunk_quality(chunk_summaries: list[Any]) -> dict[str, Any]:
    fallback_orders: list[int] = []
    fallback_ranges: list[str] = []
    for item in chunk_summaries:
        summary = getattr(item, "summary", "")
        story_progress = getattr(item, "story_progress", "")
        if summary == CHUNK_FALLBACK_SUMMARY and story_progress == CHUNK_FALLBACK_PROGRESS:
            fallback_orders.append(int(getattr(item, "order", 0) or 0))
            fallback_ranges.append(str(getattr(item, "chapter_range", "")))
    total = len(chunk_summaries)
    fallback_count = len(fallback_orders)
    ratio = (fallback_count / total) if total else 0.0
    return {
        "total_chunks": total,
        "fallback_count": fallback_count,
        "fallback_ratio": ratio,
        "fallback_orders": fallback_orders[:8],
        "fallback_ranges": [item for item in fallback_ranges[:4] if item],
    }


def _print_quality_warning(book_path: Path, report: dict[str, Any]) -> None:
    return


def _resolve_stage_dir(ref: str) -> Path:
    raw = Path(ref)
    if raw.exists():
        if raw.is_file() and raw.name == "chunk_summaries.ndjson":
            return raw.parent
        if raw.is_dir():
            return raw
    candidate = ARTIFACT_DIR / ref
    if candidate.exists() and candidate.is_dir():
        return candidate
    raise FileNotFoundError(f"Cannot resolve chunk artifact target: {ref}")


def _load_json_if_exists(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def _load_chunk_summaries(stage_dir: Path) -> list[ChunkKnowledgeSummary]:
    stream_path = stage_dir / "chunk_summaries.ndjson"
    if not stream_path.exists():
        raise FileNotFoundError(f"Missing chunk summaries: {stream_path}")
    items: list[ChunkKnowledgeSummary] = []
    for line in stream_path.read_text(encoding="utf-8-sig").splitlines():
        text = line.strip()
        if not text:
            continue
        items.append(ChunkKnowledgeSummary.model_validate(json.loads(text)))
    if not items:
        raise ValueError(f"No chunk summaries found in {stream_path}")
    items.sort(key=lambda item: item.order)
    return items


def _build_condensed_from_existing(stage_dir: Path, chunk_summaries: list[ChunkKnowledgeSummary], target_words: int) -> CondensedArtifact:
    from app.services.preprocess import build_condensed_artifact

    condensed_path = stage_dir / "condensed.json"
    if condensed_path.exists():
        payload = _load_json_if_exists(condensed_path)
        if payload:
            condensed = CondensedArtifact.model_validate(payload)
            condensed.chunk_summaries = chunk_summaries
            return condensed

    chapters: list[ChapterSlice] = []
    seen: set[str] = set()
    order = 1
    for chunk in chunk_summaries:
        chapter_ids = chunk.chapter_ids or [chunk.chunk_id]
        for chapter_id in chapter_ids:
            if chapter_id in seen:
                continue
            seen.add(chapter_id)
            chapters.append(
                ChapterSlice(
                    chapter_id=chapter_id,
                    title=chunk.chapter_range or chunk.title or chapter_id,
                    order=order,
                    start_offset=chunk.source_start_offset,
                    end_offset=chunk.source_end_offset,
                    text_preview="",
                )
            )
            order += 1
    return build_condensed_artifact(chapters, chunk_summaries, target_words=target_words)


def rebuild_from_chunks(stage_ref: str, target_words: int) -> tuple[str, NovelKnowledge, dict[str, Any]]:
    from app.services.preprocess import build_novel_knowledge_from_payload, synthesize_global_knowledge_sync
    from app.services.preprocess_pipeline import _ensure_hierarchical_layers

    stage_dir = _resolve_stage_dir(stage_ref)
    novel_id = stage_dir.name
    chunk_summaries = _load_chunk_summaries(stage_dir)
    quality_report = _inspect_chunk_quality(list(chunk_summaries))

    condensed = _build_condensed_from_existing(stage_dir, chunk_summaries, target_words)
    condensed = _ensure_hierarchical_layers(stage_dir.name, condensed, progress_callback=_progress)
    _write_json(stage_dir / "condensed.json", condensed.model_dump())
    _progress({"stage": "stage1-write", "done": 1, "total": 1, "message": f"已基于现有 chunk summaries 重建 condensed: {stage_dir / 'condensed.json'}"})

    _progress({"stage": "chunk-load", "done": len(chunk_summaries), "total": len(chunk_summaries), "message": f"已加载 {len(chunk_summaries)} 个 chunk summaries"})
    synthesis_payload = synthesize_global_knowledge_sync(stage_dir.name, condensed, progress_callback=_progress)
    _write_json(stage_dir / "synthesis.json", synthesis_payload)

    existing_knowledge_payload = _load_json_if_exists(stage_dir / "knowledge.json")
    existing_knowledge = NovelKnowledge.model_validate(existing_knowledge_payload) if existing_knowledge_payload else None
    source_path = existing_knowledge.source.source_path if existing_knowledge else ""
    title = existing_knowledge.title if existing_knowledge and existing_knowledge.title else stage_dir.name

    knowledge = build_novel_knowledge_from_payload(
        novel_id=novel_id,
        title=title,
        condensed=condensed,
        synthesis_payload=synthesis_payload,
        source_path=source_path,
        original_text="",
    )
    if existing_knowledge and source_path:
        knowledge.source.source_path = source_path
    _write_json(stage_dir / "knowledge.json", knowledge.model_dump())
    export_knowledge_db(knowledge, stage_dir / "knowledge.db")
    flat_condensed = ARTIFACT_DIR / f"{novel_id}.condensed.json"
    flat_knowledge = ARTIFACT_DIR / f"{novel_id}.knowledge.json"
    if flat_condensed.exists():
        flat_condensed.unlink()
    if flat_knowledge.exists():
        flat_knowledge.unlink()
    _progress({"stage": "complete", "done": 1, "total": 1, "message": f"已从现有 chunk summaries 修复知识库: {novel_id}"})
    return novel_id, knowledge, quality_report


def build_one(
    book_path: Path,
    target_words: int,
    chapters_per_chunk: int,
    max_chars_per_chunk: int,
    max_workers: int,
) -> tuple[str, object, dict[str, Any]]:
    from app.services.preprocess import (
        build_condensed_artifact,
        build_novel_knowledge_from_payload,
        prepare_chunk_bundles,
        read_text_with_fallback,
        summarize_chunks_threaded,
        synthesize_global_knowledge_sync,
    )
    from app.services.preprocess_pipeline import _ensure_hierarchical_layers

    raw_text = read_text_with_fallback(book_path)
    novel_id = _normalize_novel_id(book_path)
    stage_dir = ARTIFACT_DIR / novel_id
    stage_dir.mkdir(parents=True, exist_ok=True)
    chunk_stream_path = stage_dir / "chunk_summaries.ndjson"
    chunk_stream_path.write_text("", encoding="utf-8")

    _progress({"stage": "read", "done": 1, "total": 1, "message": f"读取完成: {book_path.name}"})
    chapters, bundles = prepare_chunk_bundles(raw_text, chapters_per_chunk=chapters_per_chunk, max_chars_per_chunk=max_chars_per_chunk)
    _progress({"stage": "chunking", "done": len(bundles), "total": len(bundles), "message": f"共切分 {len(chapters)} 章 / {len(bundles)} 个 chunk"})

    def persist_chunk(summary) -> None:
        with chunk_stream_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(summary.model_dump(), ensure_ascii=False) + "\n")

    chunk_summaries = summarize_chunks_threaded(
        book_path.stem,
        bundles,
        max_workers=max_workers,
        progress_callback=_progress,
        chunk_persist_callback=persist_chunk,
    )
    quality_report = _inspect_chunk_quality(list(chunk_summaries))
    condensed = build_condensed_artifact(chapters, chunk_summaries, target_words=target_words)
    condensed = _ensure_hierarchical_layers(book_path.stem, condensed, progress_callback=_progress)
    _write_json(stage_dir / "condensed.json", condensed.model_dump())
    _progress({"stage": "stage1-write", "done": 1, "total": 1, "message": f"阶段一产物已写入 {stage_dir / 'condensed.json'}"})

    synthesis_payload = synthesize_global_knowledge_sync(book_path.stem, condensed, progress_callback=_progress)
    _write_json(stage_dir / "synthesis.json", synthesis_payload)
    knowledge = build_novel_knowledge_from_payload(
        novel_id=novel_id,
        title=book_path.stem,
        condensed=condensed,
        synthesis_payload=synthesis_payload,
        source_path=str(book_path),
        original_text=raw_text,
    )

    _write_json(stage_dir / "knowledge.json", knowledge.model_dump())
    export_knowledge_db(knowledge, stage_dir / "knowledge.db")
    flat_condensed = ARTIFACT_DIR / f"{novel_id}.condensed.json"
    flat_knowledge = ARTIFACT_DIR / f"{novel_id}.knowledge.json"
    if flat_condensed.exists():
        flat_condensed.unlink()
    if flat_knowledge.exists():
        flat_knowledge.unlink()
    _progress({"stage": "complete", "done": 1, "total": 1, "message": f"完成: {book_path.name}"})
    return novel_id, knowledge, quality_report


def main() -> None:
    parser = argparse.ArgumentParser(description="Two-stage novel knowledge rebuild with progress, chunk persistence, and threaded chunk summaries.")
    parser.add_argument("--book", help="Path to one txt novel file")
    parser.add_argument("--all", action="store_true", help="Rebuild all txt files under book/")
    parser.add_argument("--from-chunks", help="Rebuild one novel knowledge from existing rebuild_artifacts/<novel_id>/chunk_summaries.ndjson")
    parser.add_argument("--all-from-chunks", action="store_true", help="Rebuild all knowledge files from existing rebuild_artifacts/*/chunk_summaries.ndjson")
    parser.add_argument("--provider", help="Temporarily use a specific model provider for this rebuild run")
    parser.add_argument("--model", help="Temporarily use a specific model name for this rebuild run")
    parser.add_argument("--target-words", type=int, default=30000, help="Approx condensed word budget per book")
    parser.add_argument("--chapters-per-chunk", type=int, default=8, help="How many chapters to group into one summary chunk")
    parser.add_argument("--max-chars-per-chunk", type=int, default=18000, help="Hard cap of raw characters per chunk before starting a new chunk")
    parser.add_argument("--max-workers", type=int, default=2, help="How many worker threads to use for chunk summaries")
    args = parser.parse_args()

    modes = [bool(args.book), bool(args.all), bool(args.from_chunks), bool(args.all_from_chunks)]
    if sum(modes) != 1:
        parser.error("Use exactly one of: --book <path>, --all, --from-chunks <target>, --all-from-chunks")

    if args.model and not args.provider:
        parser.error("--model must be used together with --provider")

    if args.provider:
        try:
            model_config_service.set_runtime_active(args.provider, args.model)
        except ValueError as exc:
            parser.error(str(exc))

    novels = {}
    if args.all:
        book_paths = sorted(BOOK_DIR.glob("*.txt"))
        if not book_paths:
            parser.error(f"No txt files found under {BOOK_DIR}")
        total_books = len(book_paths)
        for index, book_path in enumerate(book_paths, start=1):
            try:
                novel_id, knowledge, quality_report = build_one(
                    book_path,
                    args.target_words,
                    args.chapters_per_chunk,
                    args.max_chars_per_chunk,
                    args.max_workers,
                )
            except Exception as exc:
                print(f"\n[error] 构建失败: {book_path.name}")
                print(f"[error] provider/model: {model_config_service.active_provider_name()}/{model_config_service.active_model()}")
                print(f"[error] exception: {type(exc).__name__}: {exc}")
                for hint in _failure_hints(exc):
                    print(f"[hint] {hint}")
                raise
            _print_quality_warning(book_path, quality_report)
            novels[novel_id] = knowledge
    elif args.book:
        book_path = Path(args.book)
        if not book_path.exists():
            parser.error(f"Book not found: {book_path}")
        try:
            novel_id, knowledge, quality_report = build_one(
                book_path,
                args.target_words,
                args.chapters_per_chunk,
                args.max_chars_per_chunk,
                args.max_workers,
            )
        except Exception as exc:
            print(f"\n[error] 构建失败: {book_path.name}")
            print(f"[error] provider/model: {model_config_service.active_provider_name()}/{model_config_service.active_model()}")
            print(f"[error] exception: {type(exc).__name__}: {exc}")
            for hint in _failure_hints(exc):
                print(f"[hint] {hint}")
            raise
        _print_quality_warning(book_path, quality_report)
        novels[novel_id] = knowledge
    elif args.from_chunks:
        try:
            novel_id, knowledge, quality_report = rebuild_from_chunks(args.from_chunks, args.target_words)
        except Exception as exc:
            print(f"\n[error] 基于 chunk summaries 修复失败: {args.from_chunks}")
            print(f"[error] provider/model: {model_config_service.active_provider_name()}/{model_config_service.active_model()}")
            print(f"[error] exception: {type(exc).__name__}: {exc}")
            for hint in _failure_hints(exc):
                print(f"[hint] {hint}")
            raise
        _print_quality_warning(_resolve_stage_dir(args.from_chunks), quality_report)
        novels[novel_id] = knowledge
    else:
        stage_dirs = sorted(path.parent for path in ARTIFACT_DIR.glob("*/chunk_summaries.ndjson"))
        if not stage_dirs:
            parser.error(f"No chunk_summaries.ndjson found under {ARTIFACT_DIR}")
        total_dirs = len(stage_dirs)
        for index, stage_dir in enumerate(stage_dirs, start=1):
            try:
                novel_id, knowledge, quality_report = rebuild_from_chunks(str(stage_dir), args.target_words)
            except Exception as exc:
                print(f"\n[error] 基于 chunk summaries 修复失败: {stage_dir.name}")
                print(f"[error] provider/model: {model_config_service.active_provider_name()}/{model_config_service.active_model()}")
                print(f"[error] exception: {type(exc).__name__}: {exc}")
                for hint in _failure_hints(exc):
                    print(f"[hint] {hint}")
                raise
            _print_quality_warning(stage_dir, quality_report)
            novels[novel_id] = knowledge

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n[interrupt] 已手动中止知识库重建。")
