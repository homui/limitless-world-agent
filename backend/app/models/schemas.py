from __future__ import annotations

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field


class PreprocessRequest(BaseModel):
    novel_id: str = Field(..., description="Unique novel identifier")
    title: str
    text: str = Field(..., min_length=100)
    target_words: int = Field(default=8000, ge=1000, le=100000)


class SourceMetadata(BaseModel):
    source_path: str = ""
    original_word_count: int = 0
    condensed_word_count: int = 0
    compression_ratio: float = 0.0
    generated_at: str = ""
    language: str = "zh-CN"
    chapter_count: int = 0
    chunk_count: int = 0
    preprocessing_mode: str = "chapter_llm_v2"


class ChapterSlice(BaseModel):
    chapter_id: str
    title: str
    order: int
    start_offset: int = 0
    end_offset: int = 0
    text_preview: str = ""


class ChunkKnowledgeSummary(BaseModel):
    chunk_id: str
    title: str
    order: int
    chapter_range: str = ""
    chapter_ids: List[str] = Field(default_factory=list)
    source_start_offset: int = 0
    source_end_offset: int = 0
    summary: str = ""
    story_progress: str = ""
    world_facts: List[str] = Field(default_factory=list)
    history_facts: List[str] = Field(default_factory=list)
    power_facts: List[str] = Field(default_factory=list)
    faction_facts: List[str] = Field(default_factory=list)
    location_facts: List[str] = Field(default_factory=list)
    character_facts: List[str] = Field(default_factory=list)
    key_events: List[str] = Field(default_factory=list)
    public_facts: List[str] = Field(default_factory=list)
    hidden_facts: List[str] = Field(default_factory=list)
    active_characters: List[str] = Field(default_factory=list)
    present_factions: List[str] = Field(default_factory=list)
    present_locations: List[str] = Field(default_factory=list)
    visible_items: List[str] = Field(default_factory=list)
    abilities_used: List[str] = Field(default_factory=list)
    public_channel_hooks: List[str] = Field(default_factory=list)
    private_channel_hooks: List[str] = Field(default_factory=list)
    source_type: str = "narrative"
    visibility: Literal["public", "mixed", "secret"] = "mixed"
    usable_for: List[str] = Field(default_factory=list)
    style_notes: List[str] = Field(default_factory=list)
    tags: List[str] = Field(default_factory=list)
    raw_text_excerpt: str = ""


class BatchSummary(BaseModel):
    batch_id: str
    order: int
    title: str = ""
    chunk_ids: List[str] = Field(default_factory=list)
    chapter_ranges: List[str] = Field(default_factory=list)
    story_stage: str = "mid"
    summary: str = ""
    story_progress: str = ""
    key_events: List[str] = Field(default_factory=list)
    active_characters: List[str] = Field(default_factory=list)
    present_locations: List[str] = Field(default_factory=list)
    power_facts: List[str] = Field(default_factory=list)
    faction_facts: List[str] = Field(default_factory=list)
    public_facts: List[str] = Field(default_factory=list)
    hidden_facts: List[str] = Field(default_factory=list)
    tags: List[str] = Field(default_factory=list)


class StageSummary(BaseModel):
    stage_id: str
    stage: Literal["early", "mid", "late"] = "mid"
    title: str = ""
    batch_ids: List[str] = Field(default_factory=list)
    chunk_ids: List[str] = Field(default_factory=list)
    summary: str = ""
    story_progress: str = ""
    key_conflicts: List[str] = Field(default_factory=list)
    focal_characters: List[str] = Field(default_factory=list)
    focal_locations: List[str] = Field(default_factory=list)
    power_progression: List[str] = Field(default_factory=list)
    faction_movements: List[str] = Field(default_factory=list)
    tags: List[str] = Field(default_factory=list)


class CondensedArtifact(BaseModel):
    synopsis: str = ""
    background_digest: str = ""
    narrative_digest: str = ""
    salient_terms: List[str] = Field(default_factory=list)
    selected_sentences: List[str] = Field(default_factory=list)
    stage_chunks: List[str] = Field(default_factory=list)
    condensed_text: str = ""
    chapter_titles: List[str] = Field(default_factory=list)
    chapters: List[ChapterSlice] = Field(default_factory=list)
    chunk_summaries: List[ChunkKnowledgeSummary] = Field(default_factory=list)
    batch_summaries: List[BatchSummary] = Field(default_factory=list)
    stage_summaries: List[StageSummary] = Field(default_factory=list)


class WorldSpec(BaseModel):
    setting: str = ""
    tone: str = ""
    genre: str = ""
    era: str = ""
    narrative_drive: str = ""
    naming_style: str = ""
    core_conflicts: List[str] = Field(default_factory=list)
    core_rules: List[str] = Field(default_factory=list)
    taboos: List[str] = Field(default_factory=list)
    history_overview: str = ""
    story_overview: str = ""
    themes: List[str] = Field(default_factory=list)


class RealmLevel(BaseModel):
    rank: int = 0
    name: str
    description: str = ""
    advancement_requirements: List[str] = Field(default_factory=list)
    common_representatives: List[str] = Field(default_factory=list)
    combat_expectation: str = ""
    social_status: str = ""
    signature_items: List[str] = Field(default_factory=list)
    path_name: str = ""
    profession_tags: List[str] = Field(default_factory=list)


class PowerPathSpec(BaseModel):
    name: str
    alias: List[str] = Field(default_factory=list)
    overview: str = ""
    core_professions: List[str] = Field(default_factory=list)
    realm_order: List[str] = Field(default_factory=list)
    realm_explanations: Dict[str, str] = Field(default_factory=dict)
    signature_abilities: List[str] = Field(default_factory=list)
    risk_notes: List[str] = Field(default_factory=list)
    signature_items: List[str] = Field(default_factory=list)


class PowerSystemSpec(BaseModel):
    system_name: str = ""
    overview: str = ""
    realms: List[RealmLevel] = Field(default_factory=list)
    realm_order: List[str] = Field(default_factory=list)
    realm_explanations: Dict[str, str] = Field(default_factory=dict)
    realm_aliases: Dict[str, List[str]] = Field(default_factory=dict)
    paths: List[PowerPathSpec] = Field(default_factory=list)
    advancement_signals: List[str] = Field(default_factory=list)
    common_weapons: List[str] = Field(default_factory=list)
    special_resources: List[str] = Field(default_factory=list)
    resource_types: List[str] = Field(default_factory=list)
    allowed_common_weapons_by_realm: Dict[str, List[str]] = Field(default_factory=dict)
    risk_notes: List[str] = Field(default_factory=list)
    system_rules: List[str] = Field(default_factory=list)
    cross_world_adapter: List[str] = Field(default_factory=list)


class TimelineEvent(BaseModel):
    order: int = 0
    label: str
    summary: str
    importance: str = "major"
    stage: str = "mid"
    related_characters: List[str] = Field(default_factory=list)
    related_locations: List[str] = Field(default_factory=list)


class CharacterRelation(BaseModel):
    target: str
    relation: str


class CharacterCard(BaseModel):
    name: str
    aliases: List[str] = Field(default_factory=list)
    identity: str = ""
    faction: str = ""
    level: str = ""
    canonical_power: str = ""
    detailed_background: str = ""
    current_status: str = ""
    role: str = ""
    personality: str = ""
    goals: List[str] = Field(default_factory=list)
    relationships: List[CharacterRelation] = Field(default_factory=list)
    speech_style: str = ""
    public_chat_style: str = ""
    private_chat_style: str = ""
    first_impression: str = ""
    public_image: str = ""
    hidden_traits: List[str] = Field(default_factory=list)
    signature_items: List[str] = Field(default_factory=list)
    knowledge_scope: List[str] = Field(default_factory=list)
    secret_knowledge: List[str] = Field(default_factory=list)
    default_attitude_to_player_roles: Dict[str, str] = Field(default_factory=dict)
    event_presence: List[str] = Field(default_factory=list)
    event_goals: Dict[str, List[str]] = Field(default_factory=dict)
    trigger_lines: List[str] = Field(default_factory=list)


class FactionCard(BaseModel):
    name: str
    description: str = ""
    alignment: str = "neutral"
    core_members: List[str] = Field(default_factory=list)
    goals: List[str] = Field(default_factory=list)
    territory: List[str] = Field(default_factory=list)


class LocationCard(BaseModel):
    name: str
    description: str = ""
    location_type: str = ""
    danger_level: str = "medium"
    controlling_faction: str = ""
    related_events: List[str] = Field(default_factory=list)
    notable_features: List[str] = Field(default_factory=list)


class EventPhase(BaseModel):
    phase: str
    summary: str = ""
    objectives: List[str] = Field(default_factory=list)
    danger_signals: List[str] = Field(default_factory=list)


class EventTemplate(BaseModel):
    event_id: str
    name: str
    stage: str = "mid"
    summary: str
    event_type: str = ""
    objective_type: str = ""
    objective_target: str = ""
    time_pressure: str = ""
    chapter_range: str = ""
    involved_characters: List[str] = Field(default_factory=list)
    related_locations: List[str] = Field(default_factory=list)
    entry_roles: List[str] = Field(default_factory=list)
    recommended_power: str = ""
    importance_score: int = 50
    source_chunk_ids: List[str] = Field(default_factory=list)
    stakes: List[str] = Field(default_factory=list)
    trigger_context: str = ""
    canonical_outcome: str = ""
    entry_scene: str = ""
    immediate_goal: str = ""
    survival_goal: str = ""
    success_conditions: List[str] = Field(default_factory=list)
    failure_conditions: List[str] = Field(default_factory=list)
    secondary_objectives: List[str] = Field(default_factory=list)
    reward_hints: List[str] = Field(default_factory=list)
    narrative_hook: str = ""
    phase_plan: List[EventPhase] = Field(default_factory=list)
    spawn_npcs: List[str] = Field(default_factory=list)
    unlockable_npcs: List[str] = Field(default_factory=list)
    public_channel_seed: List[str] = Field(default_factory=list)
    suggested_opening_actions: List[str] = Field(default_factory=list)
    allowed_actions: List[str] = Field(default_factory=list)
    terminal_conditions: List[str] = Field(default_factory=list)


class GameNode(BaseModel):
    node_id: str
    event_id: str
    phase: str = "opening"
    story_stage: str = "mid"
    title: str = ""
    scene_brief: str = ""
    player_objective: str = ""
    survival_goal: str = ""
    objective_type: str = ""
    objective_target: str = ""
    mission_deadline: str = ""
    chapter_range: str = ""
    source_chunk_ids: List[str] = Field(default_factory=list)
    importance_score: int = 50
    entry_weight: int = 1
    allowed_actions: List[str] = Field(default_factory=list)
    recommended_actions: List[str] = Field(default_factory=list)
    mandatory_actions: List[str] = Field(default_factory=list)
    optional_actions: List[str] = Field(default_factory=list)
    active_npcs: List[str] = Field(default_factory=list)
    unlockable_npcs: List[str] = Field(default_factory=list)
    public_channel_context: List[str] = Field(default_factory=list)
    private_chat_candidates: List[str] = Field(default_factory=list)
    danger_level: str = "medium"
    failure_conditions: List[str] = Field(default_factory=list)
    success_conditions: List[str] = Field(default_factory=list)
    terminal_conditions: List[str] = Field(default_factory=list)
    next_node_candidates: List[str] = Field(default_factory=list)
    rag_queries: List[str] = Field(default_factory=list)


class EventWindow(BaseModel):
    window_id: str
    event_id: str
    title: str = ""
    story_stage: str = "mid"
    chapter_range: str = ""
    start_chunk_id: str = ""
    end_chunk_id: str = ""
    chunk_ids: List[str] = Field(default_factory=list)
    source_chunk_ids: List[str] = Field(default_factory=list)
    node_ids: List[str] = Field(default_factory=list)
    summary: str = ""
    prelude_summary: str = ""
    consequence_summary: str = ""
    player_objective: str = ""
    survival_goal: str = ""
    objective_type: str = ""
    objective_target: str = ""
    time_pressure: str = ""
    active_npcs: List[str] = Field(default_factory=list)
    involved_characters: List[str] = Field(default_factory=list)
    related_locations: List[str] = Field(default_factory=list)
    key_conflicts: List[str] = Field(default_factory=list)
    failure_conditions: List[str] = Field(default_factory=list)
    success_conditions: List[str] = Field(default_factory=list)
    public_channel_context: List[str] = Field(default_factory=list)
    selection_weight: int = 1
    importance_score: int = 50


class EventHistoryNode(BaseModel):
    history_id: str
    event_id: str
    title: str = ""
    stage: str = "mid"
    chapter_range: str = ""
    summary: str = ""
    prelude_summary: str = ""
    consequence_summary: str = ""
    objective_type: str = ""
    objective_target: str = ""
    time_pressure: str = ""
    key_characters: List[str] = Field(default_factory=list)
    key_locations: List[str] = Field(default_factory=list)
    source_chunk_ids: List[str] = Field(default_factory=list)
    window_ids: List[str] = Field(default_factory=list)
    importance_score: int = 50
    entry_weight: int = 1
    previous_event_ids: List[str] = Field(default_factory=list)
    next_event_ids: List[str] = Field(default_factory=list)
    good_event_ids: List[str] = Field(default_factory=list)
    neutral_event_ids: List[str] = Field(default_factory=list)
    bad_event_ids: List[str] = Field(default_factory=list)
    terminal: bool = False


class EventHistoryEdge(BaseModel):
    source_event_id: str
    relation: Literal["PRECEDES", "GOOD_BRANCH", "NEUTRAL_BRANCH", "BAD_BRANCH"] = "PRECEDES"
    target_event_id: str
    weight: int = 1
    summary: str = ""


class EventHistoryGraph(BaseModel):
    nodes: List[EventHistoryNode] = Field(default_factory=list)
    edges: List[EventHistoryEdge] = Field(default_factory=list)
    entry_event_ids: List[str] = Field(default_factory=list)
    terminal_event_ids: List[str] = Field(default_factory=list)


class RagChunk(BaseModel):
    chunk_id: str
    text: str
    raw_excerpt: str = ""
    tags: List[str] = Field(default_factory=list)
    character_refs: List[str] = Field(default_factory=list)
    faction_refs: List[str] = Field(default_factory=list)
    location_refs: List[str] = Field(default_factory=list)
    event_refs: List[str] = Field(default_factory=list)
    canonical_entities: List[str] = Field(default_factory=list)
    chapter_range: str = ""
    chapter_ids: List[str] = Field(default_factory=list)
    source_start_offset: int = 0
    source_end_offset: int = 0
    visibility: Literal["public", "mixed", "secret"] = "mixed"
    usable_for: List[str] = Field(default_factory=list)
    source_type: str = "narrative"
    style_weight: int = 1


class EntityNode(BaseModel):
    entity_id: str
    entity_type: Literal["character", "alias", "faction", "location", "item", "power_realm", "power_path", "event", "timeline"]
    name: str
    canonical_name: str = ""
    aliases: List[str] = Field(default_factory=list)
    description: str = ""
    attributes: Dict[str, str] = Field(default_factory=dict)


class KnowledgeGraphEdge(BaseModel):
    source_id: str
    relation: str
    target_id: str
    weight: int = 1
    evidence_chunk_ids: List[str] = Field(default_factory=list)


class WorldGraph(BaseModel):
    nodes: List[EntityNode] = Field(default_factory=list)
    edges: List[KnowledgeGraphEdge] = Field(default_factory=list)
    alias_to_entity: Dict[str, str] = Field(default_factory=dict)


class LayeredRagIndex(BaseModel):
    layers: Dict[str, List[str]] = Field(default_factory=dict)
    chunk_layers: Dict[str, List[str]] = Field(default_factory=dict)
    entity_chunks: Dict[str, List[str]] = Field(default_factory=dict)
    event_chunks: Dict[str, List[str]] = Field(default_factory=dict)
    location_chunks: Dict[str, List[str]] = Field(default_factory=dict)
    faction_chunks: Dict[str, List[str]] = Field(default_factory=dict)
    chapter_chunks: Dict[str, List[str]] = Field(default_factory=dict)
    power_term_chunks: Dict[str, List[str]] = Field(default_factory=dict)
    batch_chunks: Dict[str, List[str]] = Field(default_factory=dict)
    stage_chunks: Dict[str, List[str]] = Field(default_factory=dict)
    batch_to_chunks: Dict[str, List[str]] = Field(default_factory=dict)
    stage_to_batches: Dict[str, List[str]] = Field(default_factory=dict)
    node_to_chunks: Dict[str, List[str]] = Field(default_factory=dict)
    event_to_nodes: Dict[str, List[str]] = Field(default_factory=dict)
    event_window_chunks: Dict[str, List[str]] = Field(default_factory=dict)
    event_to_windows: Dict[str, List[str]] = Field(default_factory=dict)


class NovelKnowledge(BaseModel):
    novel_id: str
    title: str
    source: SourceMetadata = Field(default_factory=SourceMetadata)
    condensed: CondensedArtifact = Field(default_factory=CondensedArtifact)
    world: WorldSpec = Field(default_factory=WorldSpec)
    power_system: PowerSystemSpec = Field(default_factory=PowerSystemSpec)
    timeline: List[TimelineEvent] = Field(default_factory=list)
    characters: List[CharacterCard] = Field(default_factory=list)
    factions: List[FactionCard] = Field(default_factory=list)
    locations: List[LocationCard] = Field(default_factory=list)
    event_templates: List[EventTemplate] = Field(default_factory=list)
    game_nodes: List[GameNode] = Field(default_factory=list)
    event_windows: List[EventWindow] = Field(default_factory=list)
    event_history_graph: EventHistoryGraph = Field(default_factory=EventHistoryGraph)
    rag_chunks: List[RagChunk] = Field(default_factory=list)
    world_graph: WorldGraph = Field(default_factory=WorldGraph)
    layered_rag: LayeredRagIndex = Field(default_factory=LayeredRagIndex)

class PreprocessResponse(BaseModel):
    knowledge: NovelKnowledge


class GameStartRequest(BaseModel):
    novel_id: Optional[str] = None
    run_mode: Literal["free", "fixed"] = "free"


class HistoryStatusResponse(BaseModel):
    has_history: bool
    total_runs: int
    latest_session_id: str = ""
    recent_runs: List["RunHistoryEntry"] = Field(default_factory=list)


class NovelCatalogItem(BaseModel):
    novel_id: str
    title: str
    summary: str = ""
    setting: str = ""
    genre: str = ""
    era: str = ""
    tone: str = ""
    power_system: str = ""
    event_count: int = 0
    playable_node_count: int = 0
    character_count: int = 0
    core_conflicts: List[str] = Field(default_factory=list)
    key_figures: List[str] = Field(default_factory=list)


class GodSpaceIntroResponse(BaseModel):
    intro_pages: List[str]
    available_novels: List[NovelCatalogItem] = Field(default_factory=list)


class PlayerState(BaseModel):
    name: str = ""
    identity: str = ""
    status_summary: str = ""
    hp: int = 100
    energy: int = 100
    power_tier: str = "canonical"
    level: str = ""
    weapons: List[str] = Field(default_factory=list)
    artifacts: List[str] = Field(default_factory=list)
    alive: bool = True


class NpcProfile(BaseModel):
    name: str
    title: str
    identity: str
    level: str
    status: str
    personality: str
    public_goal: str
    secret: str = ""
    availability: Literal["active", "offstage", "left", "dead"] = "active"
    can_private_chat: bool = True


class NpcMemoryState(BaseModel):
    npc_name: str
    attitude: int = 0
    trust: int = 0
    suspicion: int = 0
    intimacy: int = 0
    known_facts: List[str] = Field(default_factory=list)
    recent_private_dialogues: List[str] = Field(default_factory=list)
    recent_public_observations: List[str] = Field(default_factory=list)
    commitments: List[str] = Field(default_factory=list)
    private_notes: List[str] = Field(default_factory=list)
    last_seen_status: str = ""
    last_seen_node: int = 0


class QuestState(BaseModel):
    main: str
    hidden: str
    main_progress: int = 0
    hidden_progress: int = 0


class GroupMessage(BaseModel):
    speaker: str
    content: str


class EventSourceBlock(BaseModel):
    chunk_id: str
    chapter_range: str = ""
    excerpt: str = ""


class FixedModeOption(BaseModel):
    option_id: str
    label: str
    outcome_tag: Literal["good", "neutral", "bad"] = "neutral"
    result: str = ""
    main_delta: int = 0
    hidden_delta: int = 0
    risk: int = 0


class FixedModeTurn(BaseModel):
    round_index: int
    title: str
    brief: str
    options: List[FixedModeOption] = Field(default_factory=list)
    deadline_hint: str = ""


class SessionState(BaseModel):
    session_id: str
    novel_id: str
    run_mode: Literal["free", "fixed"] = "free"
    node_index: int = 0
    turn_count: int = 0
    soft_climax_turn: int = 5
    ideal_end_turn: int = 7
    deadline_turn: int = 10
    updated_at: str = ""
    player: PlayerState
    quests: QuestState
    ended: bool = False
    outcome: Optional[str] = None
    settlement_brief: str = ""
    active_npcs: List[str] = Field(default_factory=list)
    npc_profiles: List[NpcProfile] = Field(default_factory=list)
    npc_memories: Dict[str, NpcMemoryState] = Field(default_factory=dict)

    current_event_id: str = ""
    current_event_name: str = ""
    current_event_stage: str = ""
    current_event_summary: str = ""
    current_location: str = ""
    current_node_id: str = ""
    current_window_id: str = ""
    current_history_event_id: str = ""
    current_chapter_range: str = ""
    current_story_stage: str = ""
    event_source_title: str = ""
    event_source_blocks: List[EventSourceBlock] = Field(default_factory=list)
    fixed_turns: List[FixedModeTurn] = Field(default_factory=list)
    fixed_turn_cursor: int = 0
    fixed_route_score: int = 0

    background_brief: str = ""
    player_brief: str = ""
    power_brief: str = ""
    mission_brief: str = ""
    side_tasks: List[str] = Field(default_factory=list)
    situation_brief: str = ""
    next_step_brief: str = ""
    deadline_brief: str = ""
    suggested_actions: List[str] = Field(default_factory=list)

    story_updates: List[str] = Field(default_factory=list)
    story_summaries: List[str] = Field(default_factory=list)
    action_results: List[str] = Field(default_factory=list)
    npc_results: List[str] = Field(default_factory=list)
    dm_history: List[str] = Field(default_factory=list)
    group_messages: List[GroupMessage] = Field(default_factory=list)


class GameStartResponse(BaseModel):
    session: SessionState
    opening_scene: str


class ActionRequest(BaseModel):
    session_id: str
    action: str = Field(..., min_length=1, max_length=500)


class ActionResponse(BaseModel):
    story_update: str
    turn_summary: str = ""
    situation_update: str = ""
    next_step: str = ""
    action_result: str
    npc_updates: List[str]
    accepted: bool
    suggestions: List[str]
    session: SessionState
    retrieved_context: List[str]


class ChatRequest(BaseModel):
    session_id: str
    npc_name: str
    message: str = Field(..., min_length=1, max_length=500)


class ChatResponse(BaseModel):
    npc_name: str
    reply: str
    dm_entry: str
    group_entries: List[GroupMessage] = Field(default_factory=list)
    dm_pushes: List[str] = Field(default_factory=list)
    session: SessionState


class GroupChatRequest(BaseModel):
    session_id: str
    message: str = Field(..., min_length=1, max_length=500)


class GroupChatResponse(BaseModel):
    player_entry: GroupMessage
    npc_entries: List[GroupMessage]
    dm_entries: List[str] = Field(default_factory=list)
    session: SessionState


class HealthResponse(BaseModel):
    status: Literal["ok"]
    backend: str
    agent_mode: str
    llm_ready: bool


class AgentChoice(BaseModel):
    intent: Literal["talk", "investigate", "fight", "use_item", "retreat", "invalid"]
    risk: int = Field(ge=0, le=100)
    reason: str


class RewardSummary(BaseModel):
    points: int
    unlocked: List[str]
    achievements: List[str]
    grade: Literal["S", "A", "B", "C"] = "C"
    grade_label: str = ""


class RunHistoryEntry(BaseModel):
    session_id: str
    novel_id: str
    title: str
    event_name: str = ""
    run_mode: Literal["free", "fixed"] = "free"
    run_mode_label: str = ""
    outcome: str = ""
    outcome_label: str = ""
    grade: Literal["S", "A", "B", "C"] = "C"
    grade_label: str = ""
    turn_count: int = 0
    main_progress: int = 0
    hidden_progress: int = 0
    summary: str = ""
    settlement_brief: str = ""
    rewards_text: str = ""
    story_pages: List[str] = Field(default_factory=list)
    story_page_summaries: List[str] = Field(default_factory=list)
    group_messages: List[str] = Field(default_factory=list)
    dm_history: List[str] = Field(default_factory=list)
    novella_text: str = ""
    ended_at: str = ""


class EndResponse(BaseModel):
    session: SessionState
    summary: str
    rewards: RewardSummary


class HistoryRunDetailResponse(BaseModel):
    entry: RunHistoryEntry


class HistoryNovellaResponse(BaseModel):
    session_id: str
    novella_text: str


class KnowledgeIndex(BaseModel):
    novels: Dict[str, NovelKnowledge]


class ProviderInfo(BaseModel):
    name: str
    model: str
    protocol: str
    configured: bool


class ModelConfigResponse(BaseModel):
    active_provider: str
    active_model: str
    providers: List[ProviderInfo]


class ModelSwitchRequest(BaseModel):
    provider: str
    model: Optional[str] = None

