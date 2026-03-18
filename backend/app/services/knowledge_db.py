from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Dict, List

from app.models.schemas import GameNode, NovelKnowledge

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
ARTIFACT_DIR = DATA_DIR / "rebuild_artifacts"


def knowledge_db_path(novel_id: str) -> Path:
    return ARTIFACT_DIR / novel_id / "knowledge.db"


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=OFF;

CREATE TABLE IF NOT EXISTS novels (
  novel_id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  genre TEXT,
  era TEXT,
  setting TEXT,
  story_overview TEXT,
  power_system_name TEXT
);

CREATE TABLE IF NOT EXISTS entities (
  entity_id TEXT PRIMARY KEY,
  novel_id TEXT NOT NULL,
  entity_type TEXT NOT NULL,
  name TEXT NOT NULL,
  canonical_name TEXT,
  description TEXT,
  attributes_json TEXT
);

CREATE TABLE IF NOT EXISTS aliases (
  novel_id TEXT NOT NULL,
  alias TEXT NOT NULL,
  entity_id TEXT NOT NULL,
  PRIMARY KEY (novel_id, alias)
);

CREATE TABLE IF NOT EXISTS graph_edges (
  novel_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  relation TEXT NOT NULL,
  target_id TEXT NOT NULL,
  weight INTEGER DEFAULT 1,
  evidence_chunk_ids_json TEXT,
  PRIMARY KEY (novel_id, source_id, relation, target_id)
);

CREATE TABLE IF NOT EXISTS events (
  event_id TEXT PRIMARY KEY,
  novel_id TEXT NOT NULL,
  name TEXT NOT NULL,
  stage TEXT,
  event_type TEXT,
  objective_type TEXT,
  objective_target TEXT,
  time_pressure TEXT,
  summary TEXT,
  chapter_range TEXT,
  recommended_power TEXT,
  importance_score INTEGER DEFAULT 0,
  immediate_goal TEXT,
  survival_goal TEXT,
  success_conditions_json TEXT,
  failure_conditions_json TEXT,
  secondary_objectives_json TEXT,
  source_chunk_ids_json TEXT
);

CREATE TABLE IF NOT EXISTS event_characters (
  novel_id TEXT NOT NULL,
  event_id TEXT NOT NULL,
  character_name TEXT NOT NULL,
  PRIMARY KEY (novel_id, event_id, character_name)
);

CREATE TABLE IF NOT EXISTS event_locations (
  novel_id TEXT NOT NULL,
  event_id TEXT NOT NULL,
  location_name TEXT NOT NULL,
  PRIMARY KEY (novel_id, event_id, location_name)
);

CREATE TABLE IF NOT EXISTS game_nodes (
  node_id TEXT PRIMARY KEY,
  novel_id TEXT NOT NULL,
  event_id TEXT NOT NULL,
  phase TEXT,
  story_stage TEXT,
  title TEXT,
  scene_brief TEXT,
  player_objective TEXT,
  survival_goal TEXT,
  objective_type TEXT,
  objective_target TEXT,
  mission_deadline TEXT,
  chapter_range TEXT,
  importance_score INTEGER DEFAULT 0,
  entry_weight INTEGER DEFAULT 1,
  danger_level TEXT,
  source_chunk_ids_json TEXT,
  active_npcs_json TEXT,
  recommended_actions_json TEXT,
  mandatory_actions_json TEXT,
  optional_actions_json TEXT,
  success_conditions_json TEXT,
  failure_conditions_json TEXT
);

CREATE TABLE IF NOT EXISTS event_windows (
  window_id TEXT PRIMARY KEY,
  novel_id TEXT NOT NULL,
  event_id TEXT NOT NULL,
  title TEXT,
  story_stage TEXT,
  chapter_range TEXT,
  start_chunk_id TEXT,
  end_chunk_id TEXT,
  chunk_ids_json TEXT,
  source_chunk_ids_json TEXT,
  node_ids_json TEXT,
  summary TEXT,
  prelude_summary TEXT,
  consequence_summary TEXT,
  player_objective TEXT,
  survival_goal TEXT,
  objective_type TEXT,
  objective_target TEXT,
  time_pressure TEXT,
  active_npcs_json TEXT,
  involved_characters_json TEXT,
  related_locations_json TEXT,
  key_conflicts_json TEXT,
  failure_conditions_json TEXT,
  success_conditions_json TEXT,
  public_channel_context_json TEXT,
  selection_weight INTEGER DEFAULT 1,
  importance_score INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS event_history_nodes (
  history_id TEXT PRIMARY KEY,
  novel_id TEXT NOT NULL,
  event_id TEXT NOT NULL,
  title TEXT,
  stage TEXT,
  chapter_range TEXT,
  summary TEXT,
  prelude_summary TEXT,
  consequence_summary TEXT,
  objective_type TEXT,
  objective_target TEXT,
  time_pressure TEXT,
  key_characters_json TEXT,
  key_locations_json TEXT,
  source_chunk_ids_json TEXT,
  window_ids_json TEXT,
  importance_score INTEGER DEFAULT 0,
  entry_weight INTEGER DEFAULT 1,
  previous_event_ids_json TEXT,
  next_event_ids_json TEXT,
  good_event_ids_json TEXT,
  neutral_event_ids_json TEXT,
  bad_event_ids_json TEXT,
  terminal INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS event_history_edges (
  novel_id TEXT NOT NULL,
  source_event_id TEXT NOT NULL,
  relation TEXT NOT NULL,
  target_event_id TEXT NOT NULL,
  weight INTEGER DEFAULT 1,
  summary TEXT,
  PRIMARY KEY (novel_id, source_event_id, relation, target_event_id)
);

CREATE TABLE IF NOT EXISTS rag_chunks (
  chunk_id TEXT PRIMARY KEY,
  novel_id TEXT NOT NULL,
  text TEXT,
  raw_excerpt TEXT,
  chapter_range TEXT,
  source_start_offset INTEGER DEFAULT 0,
  source_end_offset INTEGER DEFAULT 0,
  visibility TEXT,
  source_type TEXT,
  style_weight INTEGER DEFAULT 1,
  usable_for_json TEXT,
  tags_json TEXT
);

CREATE TABLE IF NOT EXISTS chunk_refs (
  novel_id TEXT NOT NULL,
  chunk_id TEXT NOT NULL,
  ref_type TEXT NOT NULL,
  ref_value TEXT NOT NULL,
  PRIMARY KEY (novel_id, chunk_id, ref_type, ref_value)
);

CREATE INDEX IF NOT EXISTS idx_aliases_alias ON aliases(alias);
CREATE INDEX IF NOT EXISTS idx_edges_source ON graph_edges(novel_id, source_id);
CREATE INDEX IF NOT EXISTS idx_edges_target ON graph_edges(novel_id, target_id);
CREATE INDEX IF NOT EXISTS idx_events_stage ON events(novel_id, stage, importance_score DESC);
CREATE INDEX IF NOT EXISTS idx_nodes_event ON game_nodes(novel_id, event_id, importance_score DESC);
CREATE INDEX IF NOT EXISTS idx_windows_event ON event_windows(novel_id, event_id, importance_score DESC);
CREATE INDEX IF NOT EXISTS idx_history_nodes_event ON event_history_nodes(novel_id, event_id, importance_score DESC);
CREATE INDEX IF NOT EXISTS idx_history_edges_source ON event_history_edges(novel_id, source_event_id, relation);
CREATE INDEX IF NOT EXISTS idx_chunk_refs_ref ON chunk_refs(novel_id, ref_type, ref_value);
"""


def _json(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False)


def export_knowledge_db(knowledge: NovelKnowledge, db_path: Path | None = None) -> Path:
    path = db_path or knowledge_db_path(knowledge.novel_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path)
    try:
        conn.executescript(SCHEMA_SQL)
        conn.execute(
            "INSERT INTO novels (novel_id, title, genre, era, setting, story_overview, power_system_name) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                knowledge.novel_id,
                knowledge.title,
                knowledge.world.genre,
                knowledge.world.era,
                knowledge.world.setting,
                knowledge.world.story_overview,
                knowledge.power_system.system_name,
            ),
        )
        for node in knowledge.world_graph.nodes:
            conn.execute(
                "INSERT INTO entities (entity_id, novel_id, entity_type, name, canonical_name, description, attributes_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    node.entity_id,
                    knowledge.novel_id,
                    node.entity_type,
                    node.name,
                    node.canonical_name,
                    node.description,
                    _json(node.attributes),
                ),
            )
        for alias, entity_id in knowledge.world_graph.alias_to_entity.items():
            conn.execute(
                "INSERT INTO aliases (novel_id, alias, entity_id) VALUES (?, ?, ?)",
                (knowledge.novel_id, alias, entity_id),
            )
        for edge in knowledge.world_graph.edges:
            conn.execute(
                "INSERT INTO graph_edges (novel_id, source_id, relation, target_id, weight, evidence_chunk_ids_json) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    knowledge.novel_id,
                    edge.source_id,
                    edge.relation,
                    edge.target_id,
                    edge.weight,
                    _json(edge.evidence_chunk_ids),
                ),
            )
        for event in knowledge.event_templates:
            conn.execute(
                """INSERT INTO events (
                    event_id, novel_id, name, stage, event_type, objective_type, objective_target, time_pressure,
                    summary, chapter_range, recommended_power, importance_score, immediate_goal, survival_goal,
                    success_conditions_json, failure_conditions_json, secondary_objectives_json, source_chunk_ids_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    event.event_id,
                    knowledge.novel_id,
                    event.name,
                    event.stage,
                    event.event_type,
                    event.objective_type,
                    event.objective_target,
                    event.time_pressure,
                    event.summary,
                    event.chapter_range,
                    event.recommended_power,
                    event.importance_score,
                    event.immediate_goal,
                    event.survival_goal,
                    _json(event.success_conditions),
                    _json(event.failure_conditions),
                    _json(event.secondary_objectives),
                    _json(event.source_chunk_ids),
                ),
            )
            for name in event.involved_characters:
                conn.execute(
                    "INSERT INTO event_characters (novel_id, event_id, character_name) VALUES (?, ?, ?)",
                    (knowledge.novel_id, event.event_id, name),
                )
            for name in event.related_locations:
                conn.execute(
                    "INSERT INTO event_locations (novel_id, event_id, location_name) VALUES (?, ?, ?)",
                    (knowledge.novel_id, event.event_id, name),
                )
        for node in knowledge.game_nodes:
            conn.execute(
                """INSERT INTO game_nodes (
                    node_id, novel_id, event_id, phase, story_stage, title, scene_brief, player_objective,
                    survival_goal, objective_type, objective_target, mission_deadline, chapter_range, importance_score,
                    entry_weight, danger_level, source_chunk_ids_json, active_npcs_json, recommended_actions_json,
                    mandatory_actions_json, optional_actions_json, success_conditions_json, failure_conditions_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    node.node_id,
                    knowledge.novel_id,
                    node.event_id,
                    node.phase,
                    node.story_stage,
                    node.title,
                    node.scene_brief,
                    node.player_objective,
                    node.survival_goal,
                    node.objective_type,
                    node.objective_target,
                    node.mission_deadline,
                    node.chapter_range,
                    node.importance_score,
                    node.entry_weight,
                    node.danger_level,
                    _json(node.source_chunk_ids),
                    _json(node.active_npcs),
                    _json(node.recommended_actions),
                    _json(node.mandatory_actions),
                    _json(node.optional_actions),
                    _json(node.success_conditions),
                    _json(node.failure_conditions),
                ),
            )
        for window in knowledge.event_windows:
            conn.execute(
                """INSERT INTO event_windows (
                    window_id, novel_id, event_id, title, story_stage, chapter_range, start_chunk_id, end_chunk_id,
                    chunk_ids_json, source_chunk_ids_json, node_ids_json, summary, prelude_summary, consequence_summary,
                    player_objective, survival_goal, objective_type, objective_target, time_pressure, active_npcs_json,
                    involved_characters_json, related_locations_json, key_conflicts_json, failure_conditions_json,
                    success_conditions_json, public_channel_context_json, selection_weight, importance_score
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    window.window_id,
                    knowledge.novel_id,
                    window.event_id,
                    window.title,
                    window.story_stage,
                    window.chapter_range,
                    window.start_chunk_id,
                    window.end_chunk_id,
                    _json(window.chunk_ids),
                    _json(window.source_chunk_ids),
                    _json(window.node_ids),
                    window.summary,
                    window.prelude_summary,
                    window.consequence_summary,
                    window.player_objective,
                    window.survival_goal,
                    window.objective_type,
                    window.objective_target,
                    window.time_pressure,
                    _json(window.active_npcs),
                    _json(window.involved_characters),
                    _json(window.related_locations),
                    _json(window.key_conflicts),
                    _json(window.failure_conditions),
                    _json(window.success_conditions),
                    _json(window.public_channel_context),
                    window.selection_weight,
                    window.importance_score,
                ),
            )
        for node in knowledge.event_history_graph.nodes:
            conn.execute(
                """INSERT INTO event_history_nodes (
                    history_id, novel_id, event_id, title, stage, chapter_range, summary, prelude_summary,
                    consequence_summary, objective_type, objective_target, time_pressure, key_characters_json,
                    key_locations_json, source_chunk_ids_json, window_ids_json, importance_score, entry_weight,
                    previous_event_ids_json, next_event_ids_json, good_event_ids_json, neutral_event_ids_json,
                    bad_event_ids_json, terminal
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    node.history_id,
                    knowledge.novel_id,
                    node.event_id,
                    node.title,
                    node.stage,
                    node.chapter_range,
                    node.summary,
                    node.prelude_summary,
                    node.consequence_summary,
                    node.objective_type,
                    node.objective_target,
                    node.time_pressure,
                    _json(node.key_characters),
                    _json(node.key_locations),
                    _json(node.source_chunk_ids),
                    _json(node.window_ids),
                    node.importance_score,
                    node.entry_weight,
                    _json(node.previous_event_ids),
                    _json(node.next_event_ids),
                    _json(node.good_event_ids),
                    _json(node.neutral_event_ids),
                    _json(node.bad_event_ids),
                    1 if node.terminal else 0,
                ),
            )
        for edge in knowledge.event_history_graph.edges:
            conn.execute(
                "INSERT INTO event_history_edges (novel_id, source_event_id, relation, target_event_id, weight, summary) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    knowledge.novel_id,
                    edge.source_event_id,
                    edge.relation,
                    edge.target_event_id,
                    edge.weight,
                    edge.summary,
                ),
            )
        for chunk in knowledge.rag_chunks:
            conn.execute(
                """INSERT INTO rag_chunks (
                    chunk_id, novel_id, text, raw_excerpt, chapter_range, source_start_offset, source_end_offset,
                    visibility, source_type, style_weight, usable_for_json, tags_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    chunk.chunk_id,
                    knowledge.novel_id,
                    chunk.text,
                    chunk.raw_excerpt,
                    chunk.chapter_range,
                    chunk.source_start_offset,
                    chunk.source_end_offset,
                    chunk.visibility,
                    chunk.source_type,
                    chunk.style_weight,
                    _json(chunk.usable_for),
                    _json(chunk.tags),
                ),
            )
            refs = [
                *[("character", value) for value in chunk.character_refs],
                *[("event", value) for value in chunk.event_refs],
                *[("location", value) for value in chunk.location_refs],
                *[("faction", value) for value in chunk.faction_refs],
                *[("entity", value) for value in chunk.canonical_entities],
                *[("chapter", value) for value in chunk.chapter_ids],
            ]
            for ref_type, ref_value in refs:
                conn.execute(
                    "INSERT OR IGNORE INTO chunk_refs (novel_id, chunk_id, ref_type, ref_value) VALUES (?, ?, ?, ?)",
                    (knowledge.novel_id, chunk.chunk_id, ref_type, ref_value),
                )
        conn.commit()
    finally:
        conn.close()
    return path


class KnowledgeDb:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    def exists(self) -> bool:
        return self.db_path.exists()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def delete(self) -> None:
        if self.db_path.exists():
            self.db_path.unlink()

    def resolve_alias(self, alias: str) -> str:
        if not alias or not self.exists():
            return alias
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT entity_id FROM aliases WHERE novel_id = (SELECT novel_id FROM novels LIMIT 1) AND alias = ?",
                (alias.strip().lower(),),
            ).fetchone()
            return str(row["entity_id"]) if row else alias
        finally:
            conn.close()

    def event_window(self, event_id: str, node_id: str = "", limit: int = 8) -> Dict[str, List[str]]:
        if not self.exists():
            return {"chunk_ids": [], "characters": [], "locations": []}
        conn = self._connect()
        try:
            chunk_ids: List[str] = []
            if node_id:
                row = conn.execute(
                    "SELECT source_chunk_ids_json, active_npcs_json FROM game_nodes WHERE node_id = ?",
                    (node_id,),
                ).fetchone()
                if row:
                    import json

                    chunk_ids.extend(json.loads(row["source_chunk_ids_json"] or "[]"))
            row = conn.execute(
                "SELECT source_chunk_ids_json FROM events WHERE event_id = ?",
                (event_id,),
            ).fetchone()
            if row:
                import json

                chunk_ids.extend(json.loads(row["source_chunk_ids_json"] or "[]"))
            characters = [
                str(item["character_name"])
                for item in conn.execute(
                    "SELECT character_name FROM event_characters WHERE event_id = ? LIMIT ?",
                    (event_id, limit),
                ).fetchall()
            ]
            locations = [
                str(item["location_name"])
                for item in conn.execute(
                    "SELECT location_name FROM event_locations WHERE event_id = ? LIMIT ?",
                    (event_id, limit),
                ).fetchall()
            ]
            return {
                "chunk_ids": list(dict.fromkeys(chunk_ids))[:limit],
                "characters": characters,
                "locations": locations,
            }
        finally:
            conn.close()

    def event_windows(self, event_id: str, limit: int = 4) -> List[Dict[str, Any]]:
        if not self.exists():
            return []
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT window_id, title, story_stage, chapter_range, chunk_ids_json, player_objective, selection_weight, importance_score
                FROM event_windows
                WHERE event_id = ?
                ORDER BY importance_score DESC, selection_weight DESC
                LIMIT ?
                """,
                (event_id, limit),
            ).fetchall()
            import json

            return [
                {
                    "window_id": str(row["window_id"]),
                    "title": str(row["title"] or ""),
                    "story_stage": str(row["story_stage"] or ""),
                    "chapter_range": str(row["chapter_range"] or ""),
                    "chunk_ids": json.loads(row["chunk_ids_json"] or "[]"),
                    "player_objective": str(row["player_objective"] or ""),
                    "selection_weight": int(row["selection_weight"] or 1),
                    "importance_score": int(row["importance_score"] or 0),
                }
                for row in rows
            ]
        finally:
            conn.close()

    def event_history_node(self, event_id: str) -> Dict[str, Any]:
        if not self.exists():
            return {}
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT history_id, event_id, title, stage, chapter_range, summary, prelude_summary, consequence_summary,
                       objective_type, objective_target, time_pressure, key_characters_json, key_locations_json,
                       source_chunk_ids_json, window_ids_json, importance_score, entry_weight,
                       previous_event_ids_json, next_event_ids_json, good_event_ids_json, neutral_event_ids_json,
                       bad_event_ids_json, terminal
                FROM event_history_nodes
                WHERE event_id = ?
                ORDER BY importance_score DESC, entry_weight DESC
                LIMIT 1
                """,
                (event_id,),
            ).fetchone()
            if not row:
                return {}
            import json
            return {
                "history_id": str(row["history_id"]),
                "event_id": str(row["event_id"]),
                "title": str(row["title"] or ""),
                "stage": str(row["stage"] or ""),
                "chapter_range": str(row["chapter_range"] or ""),
                "summary": str(row["summary"] or ""),
                "prelude_summary": str(row["prelude_summary"] or ""),
                "consequence_summary": str(row["consequence_summary"] or ""),
                "objective_type": str(row["objective_type"] or ""),
                "objective_target": str(row["objective_target"] or ""),
                "time_pressure": str(row["time_pressure"] or ""),
                "key_characters": json.loads(row["key_characters_json"] or "[]"),
                "key_locations": json.loads(row["key_locations_json"] or "[]"),
                "source_chunk_ids": json.loads(row["source_chunk_ids_json"] or "[]"),
                "window_ids": json.loads(row["window_ids_json"] or "[]"),
                "importance_score": int(row["importance_score"] or 0),
                "entry_weight": int(row["entry_weight"] or 1),
                "previous_event_ids": json.loads(row["previous_event_ids_json"] or "[]"),
                "next_event_ids": json.loads(row["next_event_ids_json"] or "[]"),
                "good_event_ids": json.loads(row["good_event_ids_json"] or "[]"),
                "neutral_event_ids": json.loads(row["neutral_event_ids_json"] or "[]"),
                "bad_event_ids": json.loads(row["bad_event_ids_json"] or "[]"),
                "terminal": bool(row["terminal"]),
            }
        finally:
            conn.close()

    def graph_neighbors(self, entity_name: str, limit: int = 12) -> Dict[str, List[str]]:
        if not self.exists():
            return {"entities": [], "events": []}
        conn = self._connect()
        try:
            entity_id = self.resolve_alias(entity_name)
            entity_rows = conn.execute(
                """
                SELECT e2.name AS name
                FROM graph_edges ge
                JOIN entities e2 ON e2.entity_id = ge.target_id
                WHERE ge.source_id = ?
                LIMIT ?
                """,
                (entity_id, limit),
            ).fetchall()
            event_rows = conn.execute(
                """
                SELECT name FROM events
                WHERE event_id IN (
                    SELECT target_id FROM graph_edges
                    WHERE source_id = ? AND relation = 'APPEARS_IN'
                )
                LIMIT ?
                """,
                (entity_id, limit),
            ).fetchall()
            return {
                "entities": [str(row["name"]) for row in entity_rows],
                "events": [str(row["name"]) for row in event_rows],
            }
        finally:
            conn.close()
