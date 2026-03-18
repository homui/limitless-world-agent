from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from app.models.schemas import (
    ActionRequest,
    ActionResponse,
    ChatRequest,
    ChatResponse,
    EndResponse,
    GameStartRequest,
    GameStartResponse,
    GodSpaceIntroResponse,
    GroupChatRequest,
    GroupChatResponse,
    HealthResponse,
    HistoryNovellaResponse,
    HistoryRunDetailResponse,
    HistoryStatusResponse,
    ModelConfigResponse,
    ModelSwitchRequest,
    PreprocessRequest,
    PreprocessResponse,
    ProviderInfo,
    SessionState,
)
from app.services.game_service import game_service
from app.services.llm_client import llm_client
from app.services.model_config import model_config_service
from app.services.preprocess import preprocess_novel_file, preprocess_novel_text

model_config_service.require_active_key()
BOOK_PATH = Path(__file__).resolve().parent.parent.parent / "book" / "诡秘之主.txt"

app = FastAPI(title="Limitless World Agent Demo", version="0.8.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("shutdown")
async def _shutdown_runtime() -> None:
    game_service.shutdown()


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(status="ok", backend="fastapi", agent_mode="llm-multi-agent-runtime", llm_ready=llm_client.is_ready())


@app.get("/api/history/status", response_model=HistoryStatusResponse)
async def history_status() -> HistoryStatusResponse:
    return game_service.history_status()


@app.get("/api/history/run/{session_id}", response_model=HistoryRunDetailResponse)
async def history_run_detail(session_id: str) -> HistoryRunDetailResponse:
    try:
        return game_service.history_run_detail(session_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="history run not found") from exc


@app.post("/api/history/run/{session_id}/novella", response_model=HistoryNovellaResponse)
async def history_run_novella(session_id: str) -> HistoryNovellaResponse:
    try:
        return await game_service.history_run_novella(session_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="history run not found") from exc


@app.post("/api/game/reset")
async def reset_game() -> dict:
    game_service.reset_all()
    return {"status": "ok"}


@app.delete("/api/knowledge/{novel_id}")
async def delete_knowledge(novel_id: str) -> dict:
    try:
        game_service.delete_knowledge(novel_id)
        return {"status": "ok", "novel_id": novel_id}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="knowledge not found") from exc


@app.get("/api/godspace/intro", response_model=GodSpaceIntroResponse)
async def godspace_intro() -> GodSpaceIntroResponse:
    return game_service.god_space_intro()


@app.get("/api/models", response_model=ModelConfigResponse)
async def list_models() -> ModelConfigResponse:
    model_config_service.reload()
    providers = []
    for name in model_config_service.provider_names():
        cfg = model_config_service.provider(name)
        providers.append(
            ProviderInfo(
                name=name,
                model=cfg.get("model", ""),
                protocol=cfg.get("protocol", "openai_compatible"),
                configured=model_config_service.has_key(name),
            )
        )
    return ModelConfigResponse(
        active_provider=model_config_service.active_provider_name(),
        active_model=model_config_service.active_model(),
        providers=providers,
    )


@app.post("/api/models/switch", response_model=ModelConfigResponse)
async def switch_model(req: ModelSwitchRequest) -> ModelConfigResponse:
    try:
        model_config_service.set_active(req.provider, req.model)
        return await list_models()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/preprocess", response_model=PreprocessResponse)
async def preprocess(req: PreprocessRequest) -> PreprocessResponse:
    knowledge = await preprocess_novel_text(novel_id=req.novel_id, title=req.title, text=req.text, target_words=req.target_words)
    game_service.preload_knowledge(knowledge)
    return PreprocessResponse(knowledge=knowledge)


@app.post("/api/preprocess/default-book", response_model=PreprocessResponse)
async def preprocess_default_book() -> PreprocessResponse:
    if not BOOK_PATH.exists():
        raise HTTPException(status_code=404, detail="default book not found")
    knowledge = await preprocess_novel_file(
        "lotm_demo",
        "诡秘之主",
        str(BOOK_PATH),
        target_words=30000,
    )
    game_service.preload_knowledge(knowledge)
    return PreprocessResponse(knowledge=knowledge)


@app.post("/api/game/start", response_model=GameStartResponse)
async def start_game(req: GameStartRequest) -> GameStartResponse:
    try:
        return await game_service.start_game(req)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/game/start-random", response_model=GameStartResponse)
async def start_random(req: GameStartRequest | None = None) -> GameStartResponse:
    try:
        return await game_service.start_random_game(req or GameStartRequest())
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/game/start-random-stream")
async def start_random_stream(req: GameStartRequest | None = None) -> StreamingResponse:
    try:
        return StreamingResponse(
            game_service.start_random_game_stream(req or GameStartRequest()),
            media_type="application/x-ndjson",
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/game/session/{session_id}", response_model=SessionState)
async def get_session(session_id: str) -> SessionState:
    try:
        return game_service.get_session(session_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="session not found") from exc


@app.post("/api/game/action", response_model=ActionResponse)
async def game_action(req: ActionRequest) -> ActionResponse:
    try:
        return await game_service.apply_action(req.session_id, req.action)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="session not found") from exc


@app.post("/api/game/action-stream")
async def game_action_stream(req: ActionRequest) -> StreamingResponse:
    try:
        return StreamingResponse(game_service.action_event_stream(req.session_id, req.action), media_type="application/x-ndjson")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="session not found") from exc


@app.post("/api/game/chat", response_model=ChatResponse)
async def chat_npc(req: ChatRequest) -> ChatResponse:
    try:
        return await game_service.chat_with_npc(req.session_id, req.npc_name, req.message)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="session not found") from exc


@app.post("/api/game/chat-stream")
async def chat_npc_stream(req: ChatRequest) -> StreamingResponse:
    try:
        return StreamingResponse(game_service.private_chat_stream(req.session_id, req.npc_name, req.message), media_type="application/x-ndjson")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="session not found") from exc


@app.post("/api/game/group-chat", response_model=GroupChatResponse)
async def group_chat(req: GroupChatRequest) -> GroupChatResponse:
    try:
        return await game_service.group_chat(req)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="session not found") from exc


@app.post("/api/game/group-chat-stream")
async def group_chat_stream(req: GroupChatRequest) -> StreamingResponse:
    try:
        return StreamingResponse(game_service.group_chat_stream(req), media_type="application/x-ndjson")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="session not found") from exc


@app.post("/api/game/end/{session_id}", response_model=EndResponse)
async def end_current_run(session_id: str) -> EndResponse:
    try:
        return game_service.end_current_run(session_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="session not found") from exc


@app.get("/api/novels/{novel_id}/chapters")
async def novel_chapters(novel_id: str) -> dict:
    try:
        return game_service.novel_chapter_index(novel_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="novel not found") from exc


@app.get("/api/novels/{novel_id}/chapter-page")
async def novel_chapter_page(
    novel_id: str,
    chapter_id: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=1600, ge=600, le=6000),
) -> dict:
    try:
        return game_service.novel_chapter_page(
            novel_id,
            chapter_id,
            page=page,
            page_size=page_size,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="novel not found") from exc
