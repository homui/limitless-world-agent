from __future__ import annotations

from pathlib import Path
from typing import Iterable

from app.models.schemas import NpcMemoryState, SessionState

MEMORY_DIR = Path(__file__).resolve().parent.parent / "data" / "memories"
MEMORY_DIR.mkdir(parents=True, exist_ok=True)
GLOBAL_MEMORY = MEMORY_DIR / "campaign_memory.md"


class MemoryService:
    def _session_dir(self, session_id: str) -> Path:
        path = MEMORY_DIR / session_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _session_file(self, session_id: str) -> Path:
        return self._session_dir(session_id) / "session.md"

    def _npc_file(self, session_id: str, npc_name: str) -> Path:
        safe_name = "".join(ch for ch in npc_name if ch.isalnum() or ch in {"_", "-"}).strip() or "npc"
        return self._session_dir(session_id) / f"npc_{safe_name}.md"

    def write_session_snapshot(self, session: SessionState) -> None:
        lines = [
            f"# Session {session.session_id}",
            f"- novel: {session.novel_id}",
            f"- node_index: {session.node_index}",
            f"- player: {session.player.name}",
            f"- identity: {session.player.identity}",
            f"- level: {session.player.level}",
            f"- current_event: {session.current_event_name}",
            f"- current_location: {session.current_location}",
            f"- main_progress: {session.quests.main_progress}",
            f"- hidden_progress: {session.quests.hidden_progress}",
            "",
            "## Story",
            *[f"- {item}" for item in session.story_updates[-8:]],
            "",
            "## Action Results",
            *[f"- {item}" for item in session.action_results[-8:]],
            "",
            "## NPC Results",
            *[f"- {item}" for item in session.npc_results[-8:]],
            "",
            "## Group Messages",
            *[f"- {msg.speaker}: {msg.content}" for msg in session.group_messages[-10:]],
        ]
        self._session_file(session.session_id).write_text("\n".join(lines), encoding="utf-8")
        for memory in session.npc_memories.values():
            self.write_npc_memory(session.session_id, memory)

    def write_npc_memory(self, session_id: str, memory: NpcMemoryState) -> None:
        lines = [
            f"# NPC {memory.npc_name}",
            f"- attitude: {memory.attitude}",
            f"- trust: {memory.trust}",
            f"- suspicion: {memory.suspicion}",
            f"- intimacy: {memory.intimacy}",
            f"- last_seen_status: {memory.last_seen_status}",
            f"- last_seen_node: {memory.last_seen_node}",
            "",
            "## Known Facts",
            *[f"- {item}" for item in memory.known_facts[-12:]],
            "",
            "## Recent Private Dialogues",
            *[f"- {item}" for item in memory.recent_private_dialogues[-12:]],
            "",
            "## Recent Public Observations",
            *[f"- {item}" for item in memory.recent_public_observations[-12:]],
            "",
            "## Commitments",
            *[f"- {item}" for item in memory.commitments[-8:]],
            "",
            "## Private Notes",
            *[f"- {item}" for item in memory.private_notes[-10:]],
        ]
        self._npc_file(session_id, memory.npc_name).write_text("\n".join(lines), encoding="utf-8")

    def read_session_snapshot(self, session_id: str, limit: int = 4000) -> str:
        path = self._session_file(session_id)
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8")[-limit:]

    def read_npc_memory(self, session_id: str, npc_name: str, limit: int = 3000) -> str:
        path = self._npc_file(session_id, npc_name)
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8")[-limit:]

    def append_campaign_memory(self, lines: Iterable[str]) -> None:
        current = GLOBAL_MEMORY.read_text(encoding="utf-8") if GLOBAL_MEMORY.exists() else "# Campaign Memory\n"
        payload = current.rstrip() + "\n\n" + "\n".join(lines).strip() + "\n"
        GLOBAL_MEMORY.write_text(payload, encoding="utf-8")

    def read_campaign_memory(self, limit: int = 4000) -> str:
        if not GLOBAL_MEMORY.exists():
            return ""
        return GLOBAL_MEMORY.read_text(encoding="utf-8")[-limit:]

    def reset_all(self) -> None:
        if not MEMORY_DIR.exists():
            return
        for path in sorted(MEMORY_DIR.rglob('*'), reverse=True):
            if path.is_file():
                path.unlink(missing_ok=True)
            elif path.is_dir() and path != MEMORY_DIR:
                path.rmdir()


memory_service = MemoryService()
