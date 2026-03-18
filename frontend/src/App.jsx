import { useEffect, useMemo, useRef, useState } from "react";
import {
  deleteKnowledge,
  endCurrentRun,
  fetchGodSpaceIntro,
  fetchHealth,
  fetchHistoryRunDetail,
  fetchHistoryStatus,
  generateHistoryNovella,
  fetchNovelChapterPage,
  fetchNovelChapters,
  fetchModels,
  fetchSession,
  resetGame,
  streamAction,
  streamGroupChat,
  streamNpcChat,
  streamStartRandomGame,
  switchModel,
} from "./api";
import ActionPanel from "./components/ActionPanel";
import GroupChatPanel from "./components/GroupChatPanel";
import NpcChatPanel from "./components/NpcChatPanel";
import SessionMeta from "./components/SessionMeta";

const SESSION_STORAGE_KEY = "lwa_session_id";

function sanitizeUiText(value) {
  const text = String(value || "").trim();
  if (!text) return "";
  if (looksCorruptedText(text)) return "";
  return text
    .replace(/\u5f53\u524d\u5207\u5165\u9636\u6bb5[:\uff1a]?\s*[a-zA-Z_-]+[\uff0c,\u3002. ]*/gi, "")
    .replace(/\bmid\b/gi, "")
    .replace(/\bopening\b/gi, "")
    .replace(/\bclimax\b/gi, "")
    .replace(/\s{2,}/g, " ")
    .trim();
}

function looksCorruptedText(value) {
  const text = String(value || "").trim();
  if (!text) return false;
  return /\?{3,}|[\ufffd]|(?:\u00e6|\u00e9|\u00e8|\u00e5|\u00e7|\u00ef).{4,}/.test(text);
}

function pickReadableText(...values) {
  for (const value of values) {
    const text = String(value || "").trim();
    if (!text) continue;
    if (!looksCorruptedText(text)) return text;
  }
  return String(values.find((value) => String(value || "").trim()) || "").trim();
}

function parseDmSpeaker(entry) {
  const text = String(entry || "").trim();
  if (!text) return "";
  const direct = text.match(/^\[[^\]]+\]\s*([^:\uff1a\]]+)[:\uff1a]/);
  if (direct) return direct[1].trim();
  const loose = text.match(/^([^:\uff1a\]]+)[:\uff1a]/);
  return loose ? loose[1].trim() : "";
}

const DEFAULT_INTRO_PAGES = [
  "\u4e3b\u795e\u7a7a\u95f4\u662f\u8fdb\u5165\u5c0f\u8bf4\u4e16\u754c\u524d\u7684\u51c6\u5907\u533a\u3002\u4f60\u4f1a\u5148\u67e5\u770b\u5f53\u524d\u53ef\u8fdb\u5165\u7684\u4e16\u754c\uff0c\u518d\u88ab\u6295\u653e\u5230\u67d0\u4e2a\u5173\u952e\u4e8b\u4ef6\u4e2d\u3002",
  "\u4f60\u4e0d\u4f1a\u66ff\u4ee3\u539f\u8457\u4e3b\u89d2\uff0c\u800c\u662f\u4ee5\u7b26\u5408\u80cc\u666f\u7684\u65b0\u8eab\u4efd\u5207\u5165\u5267\u60c5\u3002\u7cfb\u7edf\u4f1a\u8bf4\u660e\u4f60\u662f\u8c01\u3001\u8eab\u5728\u4f55\u5904\u3001\u8981\u5b8c\u6210\u4ec0\u4e48\u3002",
  "\u6bcf\u4e00\u5c40\u6700\u91cd\u8981\u7684\u76ee\u6807\u90fd\u5f88\u660e\u786e\uff1a\u6d3b\u4e0b\u6765\uff0c\u6293\u4f4f\u5173\u952e\u6536\u76ca\uff0c\u5e76\u5c3d\u91cf\u6539\u53d8\u4e8b\u4ef6\u8d70\u5411\u3002",
];

const DEFAULT_INTRO_PAGES_CLEAN = DEFAULT_INTRO_PAGES;

function EntryScreenClean({
  introPages,
  introIndex,
  setIntroIndex,
  novels,
  selectedNovelId,
  setSelectedNovelId,
  historyStatus,
  modelsInfo,
  health,
  loading,
  runMode,
  setRunMode,
  onEnter,
  onDeleteKnowledge,
  onOpenHistory,
  onOpenNovelReader,
}) {
  const selectedNovel = useMemo(
    () => novels.find((item) => item.novel_id === selectedNovelId) || novels[0] || null,
    [novels, selectedNovelId],
  );

  const recentRuns = historyStatus?.recent_runs || [];
  const selectedRuns = recentRuns.filter(
    (item) => item.novel_id === (selectedNovel?.novel_id || "") || item.title === (selectedNovel?.title || ""),
  );

  return (
    <section className="entry-layout">
      <div className="entry-column panel-block">
        <div className="panel-label">{"\u4e3b\u795e\u7a7a\u95f4\u8bf4\u660e"}</div>
        <div className="entry-copy">{introPages[introIndex] || ""}</div>
        <div className="pager-row">
          <button type="button" onClick={() => setIntroIndex((value) => Math.max(0, value - 1))} disabled={introIndex <= 0}>
            {"\u4e0a\u4e00\u9875"}
          </button>
          <span>{introPages.length ? `${introIndex + 1} / ${introPages.length}` : "0 / 0"}</span>
          <button type="button" onClick={() => setIntroIndex((value) => Math.min(introPages.length - 1, value + 1))} disabled={introIndex >= introPages.length - 1}>
            {"\u4e0b\u4e00\u9875"}
          </button>
        </div>
        <div className="entry-group">
          <div className="sub-label">{"\u6e38\u620f\u6a21\u5f0f"}</div>
          <div className="mode-switch-row">
            <button type="button" className={`mode-chip${runMode === "free" ? " is-selected" : ""}`} onClick={() => setRunMode("free")} disabled={loading}>
              {"\u81ea\u7531\u6a21\u5f0f"}
            </button>
            <button type="button" className={`mode-chip${runMode === "fixed" ? " is-selected" : ""}`} onClick={() => setRunMode("fixed")} disabled={loading}>
              {"\u56fa\u5b9a\u6a21\u5f0f"}
            </button>
          </div>
          <p className="mode-hint">
            {runMode === "fixed"
              ? "\u56fa\u5b9a\u6a21\u5f0f\u4f1a\u628a\u5f53\u524d\u4e8b\u4ef6\u538b\u7f29\u6210 5 \u5230 8 \u8f6e\uff0c\u4f60\u6bcf\u8f6e\u4ece\u7cfb\u7edf\u7ed9\u51fa\u7684\u9009\u9879\u4e2d\u9009\u62e9\u884c\u52a8\uff0c\u6700\u7ec8\u5bfc\u5411\u4e0d\u540c\u7ed3\u5c40\u3002"
              : "\u81ea\u7531\u6a21\u5f0f\u5141\u8bb8\u4f60\u81ea\u884c\u8f93\u5165\u884c\u52a8\uff0c\u7cfb\u7edf\u4f1a\u6839\u636e\u5c40\u52bf\u548c\u539f\u6587\u80cc\u666f\u5b9e\u65f6\u63a8\u8fdb\u5267\u60c5\u3002"}
          </p>
        </div>
        <div className="entry-group grid-two">
          <div>
            <div className="sub-label">{"\u5386\u53f2\u5c40\u6570"}</div>
            <div className="meta-value">{historyStatus?.total_runs || 0}</div>
          </div>
          <div>
            <div className="sub-label">{"\u6a21\u578b\u72b6\u6001"}</div>
            <div className="meta-value">{health?.llm_ready ? "\u53ef\u7528" : "\u672a\u5c31\u7eea"}</div>
          </div>
          <div>
            <div className="sub-label">{"\u5f53\u524d Provider"}</div>
            <div className="meta-value">{modelsInfo?.active_provider || "-"}</div>
          </div>
          <div>
            <div className="sub-label">{"\u5f53\u524d\u6a21\u578b"}</div>
            <div className="meta-value">{modelsInfo?.active_model || "-"}</div>
          </div>
        </div>
      </div>

      <div className="entry-column panel-block">
        <div className="panel-label">{"\u4e16\u754c\u5217\u8868"}</div>
        <div className="novel-list world-list">
          {(novels || []).map((item) => (
            <button
              key={item.novel_id}
              type="button"
              className={`novel-row world-row${selectedNovel?.novel_id === item.novel_id ? " is-selected" : ""}`}
              onClick={() => setSelectedNovelId(item.novel_id)}
            >
              <div className="novel-title-row">
                <strong>{item.title}</strong>
                <span>{item.event_count} {"\u4e2a\u5173\u952e\u4e8b\u4ef6"}</span>
              </div>
              <p>{item.summary || "\u6682\u65e0\u4e16\u754c\u7b80\u4ecb\u3002"}</p>
              <div className="novel-meta">{`\u529b\u91cf\u4f53\u7cfb\uff1a${item.power_system || "\u5f85\u8865\u5145"} / \u89d2\u8272\u6570\uff1a${item.character_count || 0}`}</div>
            </button>
          ))}
        </div>
        <button type="button" className="primary-button" onClick={onEnter} disabled={loading || !selectedNovel}>
          {"\u8fdb\u5165\u4e3b\u795e\u7a7a\u95f4"}
        </button>
      </div>

      <div className="entry-column panel-block">
        <div className="panel-label">{"\u4e16\u754c\u8be6\u60c5"}</div>
        {selectedNovel ? (
          <div className="entry-stack world-detail">
            <div className="world-detail-head">
              <strong>{selectedNovel.title}</strong>
              <span>{selectedNovel.event_count} {"\u4e2a\u5173\u952e\u4e8b\u4ef6"}</span>
            </div>
            <div className="entry-group">
              <button
                type="button"
                className="text-button danger-button"
                onClick={() => onDeleteKnowledge(selectedNovel.novel_id)}
                disabled={loading}
              >
                {"\u5220\u9664\u8be5\u77e5\u8bc6\u5e93"}
              </button>
              <button type="button" className="text-button" onClick={() => onOpenNovelReader(selectedNovel)} disabled={loading}>
                {"\u67e5\u770b\u5c0f\u8bf4\u539f\u6587"}
              </button>
            </div>
            <div className="entry-group">
              <div className="sub-label">{"\u4e16\u754c\u7b80\u4ecb"}</div>
              <p>{selectedNovel.summary || "\u6682\u65e0\u4e16\u754c\u7b80\u4ecb\u3002"}</p>
            </div>
            <div className="entry-group">
              <div className="sub-label">{"\u80cc\u666f\u8bbe\u5b9a"}</div>
              <p>{selectedNovel.setting || "\u6682\u65e0\u80cc\u666f\u8bbe\u5b9a\u3002"}</p>
            </div>
            <div className="entry-group grid-two">
              <div>
                <div className="sub-label">{"\u529b\u91cf\u4f53\u7cfb"}</div>
                <div className="meta-value">{selectedNovel.power_system || "\u5f85\u8865\u5145"}</div>
              </div>
              <div>
                <div className="sub-label">{"\u53d9\u4e8b\u6c14\u8d28"}</div>
                <div className="meta-value">{selectedNovel.tone || "\u5f85\u8865\u5145"}</div>
              </div>
            </div>
            <div className="entry-group">
              <div className="sub-label">{"\u6838\u5fc3\u51b2\u7a81"}</div>
              <ul className="plain-list compact-list">
                {(selectedNovel.core_conflicts || []).length
                  ? selectedNovel.core_conflicts.map((item) => <li key={item}>{item}</li>)
                  : <li>{"\u6682\u65e0\u6838\u5fc3\u51b2\u7a81\u6458\u8981\u3002"}</li>}
              </ul>
            </div>
            <div className="entry-group">
              <div className="sub-label">{"\u5173\u952e\u4eba\u7269"}</div>
              <div className="tag-row">
                {(selectedNovel.key_figures || []).length
                  ? selectedNovel.key_figures.map((item) => <span key={item} className="tag-chip">{item}</span>)
                  : <span className="empty-text">{"\u6682\u65e0\u5173\u952e\u4eba\u7269\u3002"}</span>}
              </div>
            </div>
            <div className="entry-group">
              <div className="dialog-header history-dialog-subhead">
                <div className="sub-label">{"\u5386\u53f2\u7ecf\u5386"}</div>
                <span className="empty-text">{selectedRuns.length ? `\u5171 ${selectedRuns.length} \u6761` : "\u8fd8\u6ca1\u6709\u5386\u53f2\u8bb0\u5f55"}</span>
              </div>
              {selectedRuns.length ? (
                <div className="history-list compact-history-list">
                  {selectedRuns.slice(0, 6).map((item) => (
                    <article key={item.session_id} className="history-card">
                      <div className="history-card-head">
                        <strong>{sanitizeUiText(item.event_name || item.title)}</strong>
                        <span className={`grade-badge grade-${String(item.grade || "C").toLowerCase()}`}>{item.grade}</span>
                      </div>
                      <div className="history-card-meta">
                        <span>{sanitizeUiText(item.run_mode_label || "")}</span>
                        <span>{sanitizeUiText(item.outcome_label || "\u672a\u7ed3\u7b97")}</span>
                        <span>{item.turn_count} {"\u56de\u5408"}</span>
                      </div>
                      <p>{sanitizeUiText(item.summary || item.settlement_brief)}</p>
                      <div className="history-card-actions">
                        <button type="button" className="text-button" onClick={() => onOpenHistory(item.session_id)}>
                          {"\u67e5\u770b\u7ecf\u5386"}
                        </button>
                        <button
                          type="button"
                          className="text-button"
                          onClick={() => onOpenHistory(item.session_id, { generateNovella: true })}
                        >
                          {"\u751f\u6210\u77ed\u7bc7\u5c0f\u8bf4"}
                        </button>
                      </div>
                    </article>
                  ))}
                </div>
              ) : (
                <p className="empty-text">{"\u8fdb\u5165\u8fd9\u4e2a\u4e16\u754c\u5e76\u5b8c\u6210\u4e00\u6b21\u4e8b\u4ef6\u540e\uff0c\u8fd9\u91cc\u4f1a\u663e\u793a\u4f60\u7684\u5386\u53f2\u7ecf\u5386\u3002"}</p>
              )}
            </div>
          </div>
        ) : (
          <p className="empty-text">{"\u5f53\u524d\u6ca1\u6709\u53ef\u67e5\u770b\u7684\u4e16\u754c\u3002"}</p>
        )}
      </div>
    </section>
  );
}

function ObjectiveBoard({ session }) {
  const sideTasks = (session.side_tasks || []).filter(Boolean).slice(0, 3);
  return (
    <section className="panel-block briefing-board">
      <div className="briefing-head">
        <div className="panel-label">{"\u4efb\u52a1\u9762\u677f"}</div>
      </div>
      <div className="briefing-content is-expanded">
        <div className="briefing-row">
          <div className="sub-label">{"\u4e3b\u76ee\u6807"}</div>
          <p>{sanitizeUiText(session.mission_brief) || "\u5f53\u524d\u4e3b\u76ee\u6807\u5c1a\u672a\u751f\u6210\u3002"}</p>
        </div>
        <div className="briefing-row">
          <div className="sub-label">{"\u652f\u7ebf\u76ee\u6807"}</div>
          <ul className="plain-list compact-list">
            {sideTasks.length ? sideTasks.map((item) => <li key={item}>{sanitizeUiText(item)}</li>) : <li>{"\u5f53\u524d\u6ca1\u6709\u652f\u7ebf\u76ee\u6807\u3002"}</li>}
          </ul>
        </div>
        <div className="briefing-row">
          <div className="sub-label">{"\u5b8c\u6210\u65f6\u9650"}</div>
          <p>{sanitizeUiText(session.deadline_brief) || `\u8bf7\u5728\u7b2c ${session.deadline_turn || 10} \u56de\u5408\u524d\u5b8c\u6210\u5173\u952e\u76ee\u6807\u3002`}</p>
        </div>
      </div>
    </section>
  );
}

function SituationBoard({ session }) {
  const latestSummary = sanitizeUiText((session.story_summaries || []).slice(-1)[0] || "");
  return (
    <section className="panel-block briefing-board">
      <div className="briefing-head">
        <div className="panel-label">{"\u5c40\u52bf\u9762\u677f"}</div>
      </div>
      <div className="briefing-content is-expanded">
        <div className="briefing-row">
          <div className="sub-label">{"\u5f53\u524d\u80cc\u666f"}</div>
          <p>{sanitizeUiText(session.background_brief) || "\u5f53\u524d\u80cc\u666f\u4fe1\u606f\u5c1a\u672a\u751f\u6210\u3002"}</p>
        </div>
        <div className="briefing-row">
          <div className="sub-label">{"\u5f53\u524d\u5c40\u52bf"}</div>
          <p>{sanitizeUiText(session.situation_brief) || "\u5f53\u524d\u5c40\u52bf\u4fe1\u606f\u5c1a\u672a\u751f\u6210\u3002"}</p>
        </div>
        <div className="briefing-row">
          <div className="sub-label">{"\u672c\u8f6e\u603b\u7ed3"}</div>
          <p>{latestSummary || "\u672c\u8f6e\u8fd8\u6ca1\u6709\u65b0\u7684\u603b\u7ed3\u3002"}</p>
        </div>
        <div className="briefing-row">
          <div className="sub-label">{"\u4e0b\u4e00\u6b65\u5efa\u8bae"}</div>
          <p>{sanitizeUiText(session.next_step_brief) || "\u5148\u89c2\u5bdf\u5173\u952e\u4eba\u7269\u7684\u52a8\u5411\uff0c\u518d\u51b3\u5b9a\u4e0b\u4e00\u6b65\u3002"}</p>
        </div>
      </div>
    </section>
  );
}

function CharacterRail({ profiles, activeName, unreadCounts = {}, onPick }) {
  return (
    <section className="panel-block character-rail">
      <div className="panel-label">{"\u76f8\u5173\u4eba\u7269"}</div>
      <div className="avatar-list">
        {(profiles || []).map((profile) => {
          const isActive = activeName === profile.name;
          const unread = Number(unreadCounts[profile.name] || 0);
          return (
            <button
              key={profile.name}
              type="button"
              className={isActive ? "avatar-item is-active" : "avatar-item"}
              disabled={!profile.can_private_chat}
              onClick={() => onPick(profile.name)}
              title={`${profile.name} / ${profile.status || ""}`}
            >
              <span className="avatar-face">
                {profile.name.slice(0, 1)}
                {unread > 0 ? <span className="avatar-badge">{unread > 9 ? "9+" : unread}</span> : null}
              </span>
              <span className="avatar-meta">
                <strong>{profile.name}</strong>
                <span>{profile.title}</span>
                <span>{profile.level || "\u5883\u754c\u5f85\u5224\u5b9a"}</span>
                <span className={`npc-state npc-${profile.availability || "idle"}`}>{profile.status}</span>
              </span>
            </button>
          );
        })}
      </div>
    </section>
  );
}

function StoryStage({
  pages,
  summaries,
  activePage,
  tempStory,
  showSummary,
  onToggleSummary,
  onPrev,
  onNext,
  hasEventSource,
  onOpenEventSource,
  session,
}) {
  const bodyText = sanitizeUiText(tempStory || pages[activePage] || "");
  const summaryText = sanitizeUiText((summaries || [])[activePage] || "");
  const pageText = showSummary && summaryText ? summaryText : bodyText;
  return (
    <section className="panel-block story-stage">
      <div className="story-toolbar">
        <div className="panel-label">{"\u5267\u60c5\u53d1\u5c55"}</div>
        <div className="pager-row">
          <button type="button" onClick={onPrev} disabled={activePage <= 0}>{"\u4e0a\u4e00\u9875"}</button>
          <span>{pages.length ? `${activePage + 1} / ${pages.length}` : "0 / 0"}</span>
          <button type="button" onClick={onNext} disabled={activePage >= pages.length - 1}>{"\u4e0b\u4e00\u9875"}</button>
        </div>
      </div>
      <div className="story-shell">
        <ObjectiveBoard session={session} />
        <div className="story-paper">
          <p>{pageText || "\u5f53\u524d\u8fd8\u6ca1\u6709\u65b0\u7684\u5267\u60c5\u63a8\u8fdb\u3002"}</p>
        </div>
        <SituationBoard session={session} />
      </div>
      <div className="story-toolbar story-toolbar-secondary">
        <button type="button" onClick={onToggleSummary}>{showSummary ? "\u67e5\u770b\u6b63\u6587" : "\u67e5\u770b\u603b\u7ed3"}</button>
        {hasEventSource ? <button type="button" onClick={onOpenEventSource}>{"\u67e5\u770b\u751f\u6210\u8be5\u4e8b\u4ef6\u7684\u539f\u6587"}</button> : null}
      </div>
    </section>
  );
}

function EventSourceDialog({ title, blocks, onClose }) {
  if (!blocks?.length) return null;

  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <div className="drawer-panel source-drawer" onClick={(e) => e.stopPropagation()}>
        <div className="dialog-header">
          <div>
            <div className="panel-label">{title || "\u4e8b\u4ef6\u539f\u6587"}</div>
            <p>{"\u4ee5\u4e0b\u5185\u5bb9\u6765\u81ea\u5f53\u524d\u4e8b\u4ef6\u5bf9\u5e94\u7684\u539f\u6587\u7247\u6bb5\uff0c\u7528\u4e8e\u8bf4\u660e\u8fd9\u6b21\u5207\u5165\u70b9\u7684\u4e0a\u4e0b\u6587\u3002"}</p>
          </div>
          <button type="button" onClick={onClose}>{"\u5173\u95ed"}</button>
        </div>
        <div className="source-block-list">
          {blocks.map((block) => (
            <section key={block.chunk_id} className="source-block">
              <div className="source-block-head">
                <strong>{block.chapter_range || block.chunk_id}</strong>
                <span>{block.chunk_id}</span>
              </div>
              <p>{block.excerpt}</p>
            </section>
          ))}
        </div>
      </div>
    </div>
  );
}

function PowerSystemDialog({ text, onClose }) {
  if (!text) return null;

  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <div className="drawer-panel source-drawer" onClick={(e) => e.stopPropagation()}>
        <div className="dialog-header">
          <div>
            <div className="panel-label">{"\u529b\u91cf\u4f53\u7cfb"}</div>
            <p>{"\u8fd9\u91cc\u5c55\u793a\u5f53\u524d\u4e16\u754c\u7684\u4fee\u70bc\u4f53\u7cfb\u3001\u804c\u4e1a\u8def\u5f84\u6216\u5e8f\u5217\u8bbe\u5b9a\u3002"}</p>
          </div>
          <button type="button" onClick={onClose}>{"\u5173\u95ed"}</button>
        </div>
        <section className="source-block power-block">
          <p>{sanitizeUiText(text)}</p>
        </section>
      </div>
    </div>
  );
}

function HistoryRunDialog({ visible, loading, error, detail, novellaLoading, onClose, onGenerateNovella }) {
  if (!visible) return null;
  const entry = detail?.entry || null;
  return (
    <div className="dialog-backdrop settlement-backdrop" onClick={onClose}>
      <div className="dialog-panel history-run-dialog" onClick={(e) => e.stopPropagation()}>
        <div className="dialog-header">
          <div>
            <div className="panel-label">{"\u5386\u53f2\u7ecf\u5386"}</div>
            <p>{entry ? `${sanitizeUiText(entry.title)} / ${sanitizeUiText(entry.event_name || "\u672a\u547d\u540d\u4e8b\u4ef6")}` : "\u6b63\u5728\u52a0\u8f7d"}</p>
          </div>
          <button type="button" onClick={onClose}>{"\u5173\u95ed"}</button>
        </div>
        {loading ? <p className="empty-text">{"\u6b63\u5728\u52a0\u8f7d\u5386\u53f2\u8bb0\u5f55..."}</p> : null}
        {error ? <p className="empty-text">{error}</p> : null}
        {entry ? (
          <>
            <section className="source-block settlement-grid history-metrics">
              <div>
                <div className="sub-label">{"\u6a21\u5f0f"}</div>
                <p>{sanitizeUiText(entry.run_mode_label)}</p>
              </div>
              <div>
                <div className="sub-label">{"\u8bc4\u7ea7"}</div>
                <p>{`${entry.grade} ${sanitizeUiText(entry.grade_label)}`}</p>
              </div>
              <div>
                <div className="sub-label">{"\u56de\u5408"}</div>
                <p>{entry.turn_count}</p>
              </div>
            </section>
            <section className="source-block power-block">
              <div className="sub-label">{"\u672c\u5c40\u603b\u7ed3"}</div>
              <p>{sanitizeUiText(entry.settlement_brief || entry.summary)}</p>
            </section>
            <section className="source-block power-block">
              <div className="sub-label">{"\u5267\u60c5\u6d41\u7a0b"}</div>
              <div className="history-pages">
                {(entry.story_pages || []).map((item, index) => (
                  <article key={`${entry.session_id}-page-${index}`} className="history-page-card">
                    <strong>{`\u7b2c ${index + 1} \u6bb5`}</strong>
                    <p>{sanitizeUiText(item)}</p>
                  </article>
                ))}
              </div>
            </section>
            {entry.group_messages?.length ? (
              <section className="source-block power-block">
                <div className="sub-label">{"\u7fa4\u804a\u8bb0\u5f55"}</div>
                <div className="history-lines">
                  {entry.group_messages.map((item, index) => <p key={`${entry.session_id}-group-${index}`}>{sanitizeUiText(item)}</p>)}
                </div>
              </section>
            ) : null}
            {entry.dm_history?.length ? (
              <section className="source-block power-block">
                <div className="sub-label">{"\u79c1\u804a\u8bb0\u5f55"}</div>
                <div className="history-lines">
                  {entry.dm_history.map((item, index) => <p key={`${entry.session_id}-dm-${index}`}>{sanitizeUiText(item)}</p>)}
                </div>
              </section>
            ) : null}
            <section className="source-block power-block">
              <div className="dialog-header history-dialog-subhead">
                <div className="sub-label">{"\u77ed\u7bc7\u5c0f\u8bf4"}</div>
                <button type="button" className="text-button" onClick={onGenerateNovella} disabled={novellaLoading}>
                  {novellaLoading ? "\u6b63\u5728\u751f\u6210..." : "\u6839\u636e\u8fd9\u6bb5\u7ecf\u5386\u751f\u6210\u77ed\u7bc7"}
                </button>
              </div>
              <p>{sanitizeUiText(entry.novella_text) || "\u70b9\u51fb\u53f3\u4e0a\u89d2\u6309\u94ae\u540e\uff0c\u7cfb\u7edf\u4f1a\u628a\u8fd9\u6b21\u4e8b\u4ef6\u7684\u5267\u60c5\u3001NPC \u5bf9\u8bdd\u548c\u73a9\u5bb6\u884c\u52a8\u6539\u5199\u6210\u4e00\u7bc7\u77ed\u7bc7\u5c0f\u8bf4\u3002"}</p>
            </section>
          </>
        ) : null}
      </div>
    </div>
  );
}

function SettlementDialog({ visible, snapshot, onConfirm }) {
  if (!visible || !snapshot) return null;

  return (
    <div className="dialog-backdrop settlement-backdrop">
      <div className="dialog-panel settlement-dialog" onClick={(e) => e.stopPropagation()}>
        <div className="dialog-header">
          <div>
            <div className="panel-label">{"\u672c\u5c40\u7ed3\u7b97"}</div>
            <p>{sanitizeUiText(snapshot.title)}{snapshot.eventName ? ` / ${sanitizeUiText(snapshot.eventName)}` : ""}</p>
          </div>
        </div>
        <section className="source-block settlement-hero">
          <div className="settlement-grade">{snapshot.grade || "C"}</div>
          <div className="settlement-meta">
            <strong>{sanitizeUiText(snapshot.gradeLabel) || "\u672a\u8bc4\u7ea7"}</strong>
            <p>{sanitizeUiText(snapshot.outcomeLabel) || "\u672c\u5c40\u5df2\u7ed3\u675f"}</p>
            <p>{sanitizeUiText(snapshot.runModeLabel) || ""}</p>
          </div>
        </section>
        <section className="source-block settlement-grid">
          <div>
            <div className="sub-label">{"\u56de\u5408\u6570"}</div>
            <p>{snapshot.turnCount}</p>
          </div>
          <div>
            <div className="sub-label">{"\u4e3b\u7ebf\u63a8\u8fdb"}</div>
            <p>{snapshot.mainProgress}%</p>
          </div>
          <div>
            <div className="sub-label">{"\u9690\u85cf\u63a8\u8fdb"}</div>
            <p>{snapshot.hiddenProgress}%</p>
          </div>
        </section>
        <section className="source-block power-block">
          <div className="sub-label">{"\u603b\u7ed3"}</div>
          <p>{sanitizeUiText(snapshot.summary) || "\u672c\u5c40\u603b\u7ed3\u6682\u672a\u751f\u6210\u3002"}</p>
        </section>
        {snapshot.rewardsText ? (
          <section className="source-block power-block">
            <div className="sub-label">{"\u5956\u52b1\u4e0e\u8bb0\u5f55"}</div>
            <p>{sanitizeUiText(snapshot.rewardsText)}</p>
          </section>
        ) : null}
        <div className="dialog-actions">
          <button type="button" className="primary-button" onClick={onConfirm}>{"\u8fd4\u56de\u4e3b\u795e\u7a7a\u95f4"}</button>
        </div>
      </div>
    </div>
  );
}

function ConfirmDialog({ visible, title, description, confirmText, cancelText = "\u53d6\u6d88", tone = "default", loading = false, onConfirm, onCancel }) {
  if (!visible) return null;

  return (
    <div className="dialog-backdrop settlement-backdrop" onClick={onCancel}>
      <div className="dialog-panel settlement-dialog confirm-dialog" onClick={(e) => e.stopPropagation()}>
        <div className="dialog-header">
          <div>
            <div className="panel-label">{title || "\u786e\u8ba4\u64cd\u4f5c"}</div>
            <p>{description || ""}</p>
          </div>
        </div>
        <div className="dialog-actions confirm-dialog-actions">
          <button type="button" onClick={onCancel} disabled={loading}>{cancelText}</button>
          <button type="button" className={tone === "danger" ? "danger-solid-button" : "primary-button"} onClick={onConfirm} disabled={loading}>
            {loading ? "\u5904\u7406\u4e2d..." : (confirmText || "\u786e\u8ba4")}
          </button>
        </div>
      </div>
    </div>
  );
}

function NovelReaderDialog({
  visible,
  loading,
  error,
  novelTitle,
  chapters,
  chapterId,
  chapterTitle,
  page,
  totalPages,
  text,
  onClose,
  onSelectChapter,
  onPrevChapter,
  onNextChapter,
  onPrevPage,
  onNextPage,
  hasPrevChapter,
  hasNextChapter,
}) {
  if (!visible) return null;
  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <div className="drawer-panel source-drawer novel-reader-drawer" onClick={(e) => e.stopPropagation()}>
        <div className="dialog-header">
          <div>
            <div className="panel-label">{novelTitle || "\u5c0f\u8bf4\u539f\u6587"}</div>
            <p>{chapterTitle || "\u672a\u547d\u540d\u7ae0\u8282"}{totalPages ? ` \u00b7 \u7b2c ${page}/${totalPages} \u9875` : ""}</p>
          </div>
          <button type="button" onClick={onClose}>{"\u5173\u95ed"}</button>
        </div>
        <div className="entry-group">
          <div className="sub-label">{"\u7ae0\u8282\u5217\u8868"}</div>
          <select className="reader-chapter-select" value={chapterId || ""} onChange={(e) => onSelectChapter(e.target.value)} disabled={loading}>
            {(chapters || []).map((item) => (
              <option key={item.chapter_id} value={item.chapter_id}>
                {item.order ? `${item.order}. ` : ""}{item.title}
              </option>
            ))}
          </select>
        </div>
        <div className="pager-row chapter-pager-row">
          <button type="button" onClick={onPrevChapter} disabled={loading || !hasPrevChapter}>{"\u4e0a\u4e00\u7ae0"}</button>
          <span>{chapterTitle || "\u672a\u547d\u540d\u7ae0\u8282"}</span>
          <button type="button" onClick={onNextChapter} disabled={loading || !hasNextChapter}>{"\u4e0b\u4e00\u7ae0"}</button>
        </div>
        <section className="source-block power-block novel-reader-body">
          {error ? <p>{error}</p> : <p>{text || (loading ? "\u6b63\u5728\u52a0\u8f7d\u539f\u6587..." : "\u5f53\u524d\u7ae0\u8282\u6682\u65e0\u5185\u5bb9\u3002")}</p>}
        </section>
        <div className="pager-row">
          <button type="button" onClick={onPrevPage} disabled={loading || page <= 1}>{"\u4e0a\u4e00\u9875"}</button>
          <span>{totalPages ? `${page}/${totalPages}` : "0/0"}</span>
          <button type="button" onClick={onNextPage} disabled={loading || page >= totalPages}>{"\u4e0b\u4e00\u9875"}</button>
        </div>
      </div>
    </div>
  );
}

function ResultPanel({ title, items, emptyText }) {
  return (
    <section className="panel-block result-panel">
      <div className="panel-label">{title}</div>
      <div className="result-log">
        {items?.length ? items.map((item, index) => <p key={String(title) + "-" + String(index)}>{item}</p>) : <p className="empty-text">{emptyText}</p>}
      </div>
    </section>
  );
}

function NpcDialog({ profile, dmHistory, tempDm, disabled, onClose, onSend }) {
  if (!profile) return null;
  const messages = [...(dmHistory || [])];
  if (tempDm) messages.push(`[\u53d1\u9001\u4e2d] ${profile.name}: ${tempDm}`);

  return (
    <div className="dialog-backdrop" onClick={onClose}>
      <div className="dialog-panel" onClick={(e) => e.stopPropagation()}>
        <div className="dialog-header">
          <div>
            <div className="panel-label">{profile.name}</div>
            <p>{profile.title}</p>
            <p>{profile.identity}</p>
            <p>{`\u5883\u754c / \u5e8f\u5217\uff1a${profile.level || "\u5f85\u5224\u5b9a"}`}</p>
            <p>{`\u5f53\u524d\u72b6\u6001\uff1a${profile.status || "\u6682\u65e0\u72b6\u6001"}`}</p>
          </div>
          <button type="button" onClick={onClose}>{"\u5173\u95ed"}</button>
        </div>
        <div className="dialog-history">
          {messages.length ? messages.map((message, index) => <p key={index}>{message}</p>) : <p className="empty-text">{"\u5f53\u524d\u8fd8\u6ca1\u6709\u79c1\u804a\u8bb0\u5f55\u3002"}</p>}
        </div>
        {!profile.can_private_chat ? <div className="disabled-note">{"\u8fd9\u4e2a NPC \u5f53\u524d\u4e0d\u80fd\u53d1\u8d77\u79c1\u804a\u3002"}</div> : null}
        <NpcChatPanel profile={profile} disabled={disabled || !profile.can_private_chat} onSend={onSend} />
      </div>
    </div>
  );
}

function BootScreen({ progressEvents, loading }) {
  const latest = progressEvents[progressEvents.length - 1] || null;
  return (
    <section className="boot-layout">
      <div className="panel-block boot-panel">
        <div className="panel-label">{"\u8fdb\u5165\u4e16\u754c\u4e2d"}</div>
        <div className="boot-current">
          <strong>{latest?.message || "\u6b63\u5728\u51c6\u5907\u672c\u6b21\u4e8b\u4ef6..."}</strong>
          {latest?.title ? <p>{`\u4e16\u754c\uff1a${latest.title}`}</p> : null}
          {latest?.event_name ? <p>{`\u4e8b\u4ef6\uff1a${latest.event_name}`}</p> : null}
          {latest?.player_name ? <p>{`\u8eab\u4efd\uff1a${latest.player_name} / ${latest.player_level}`}</p> : null}
        </div>
        <div className="boot-log">
          {progressEvents.map((item, index) => (
            <div key={`${item.stage}-${index}`} className="boot-log-row">
              <span>{index + 1}.</span>
              <div>
                <strong>{item.stage}</strong>
                <p>{item.message}</p>
              </div>
            </div>
          ))}
        </div>
        <div className="boot-hint">{loading ? "\u6b63\u5728\u751f\u6210\u5267\u60c5\u3001\u4eba\u7269\u548c\u4e8b\u4ef6\u4e0a\u4e0b\u6587\uff0c\u8bf7\u7a0d\u5019\u3002" : "\u51c6\u5907\u5b8c\u6210\u540e\u4f1a\u81ea\u52a8\u8fdb\u5165\u4e8b\u4ef6\u3002"}</div>
      </div>
    </section>
  );
}

export default function App() {
  const [phase, setPhase] = useState("gate");
  const [historyStatus, setHistoryStatus] = useState({ has_history: false, total_runs: 0, latest_session_id: "", recent_runs: [] });
  const [introPages, setIntroPages] = useState(DEFAULT_INTRO_PAGES_CLEAN);
  const [novels, setNovels] = useState([]);
  const [selectedNovelId, setSelectedNovelId] = useState("");
  const [introIndex, setIntroIndex] = useState(0);
  const [modelsInfo, setModelsInfo] = useState(null);
  const [activeProvider, setActiveProvider] = useState("");
  const [health, setHealth] = useState(null);
  const [session, setSession] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [streamState, setStreamState] = useState("");
  const [tempStory, setTempStory] = useState("");
  const [tempDm, setTempDm] = useState("");
  const [activePage, setActivePage] = useState(0);
  const [activeNpcName, setActiveNpcName] = useState("");
  const [showNpcDialog, setShowNpcDialog] = useState(false);
  const [dmSeenCounts, setDmSeenCounts] = useState({});
  const [npcToast, setNpcToast] = useState("");
  const lastDmCountsRef = useRef({});
  const [bootProgress, setBootProgress] = useState([]);
  const [showEventSource, setShowEventSource] = useState(false);
  const [showPowerSystem, setShowPowerSystem] = useState(false);
  const [showNovelReader, setShowNovelReader] = useState(false);
  const [readerNovelId, setReaderNovelId] = useState("");
  const [readerNovelTitle, setReaderNovelTitle] = useState("");
  const [readerChapters, setReaderChapters] = useState([]);
  const [readerChapterId, setReaderChapterId] = useState("");
  const [readerChapterTitle, setReaderChapterTitle] = useState("");
  const [readerPage, setReaderPage] = useState(1);
  const [readerTotalPages, setReaderTotalPages] = useState(1);
  const [readerText, setReaderText] = useState("");
  const [readerLoading, setReaderLoading] = useState(false);
  const [readerError, setReaderError] = useState("");
  const [showStorySummary, setShowStorySummary] = useState(false);
  const [showHistoryDialog, setShowHistoryDialog] = useState(false);
  const [historyDetail, setHistoryDetail] = useState(null);
  const [historyDetailLoading, setHistoryDetailLoading] = useState(false);
  const [historyDetailError, setHistoryDetailError] = useState("");
  const [historyNovellaLoading, setHistoryNovellaLoading] = useState(false);
  const [showSettlementDialog, setShowSettlementDialog] = useState(false);
  const [settlementSnapshot, setSettlementSnapshot] = useState(null);
  const [confirmDialog, setConfirmDialog] = useState(null);
  const [runMode, setRunMode] = useState("free");

  useEffect(() => {
    if (!selectedNovelId && novels.length) {
      setSelectedNovelId(novels[0].novel_id);
    }
  }, [novels, selectedNovelId]);

  useEffect(() => {
    Promise.all([fetchHistoryStatus(), fetchGodSpaceIntro(), fetchModels(), fetchHealth()])
      .then(async ([history, intro, models, healthState]) => {
        setHistoryStatus(history);
        setIntroPages(intro.intro_pages?.length ? intro.intro_pages : DEFAULT_INTRO_PAGES_CLEAN);
        setNovels(intro.available_novels || []);
        setModelsInfo(models);
        setActiveProvider(models.active_provider);
        setHealth(healthState);

        const localSessionId = window.localStorage.getItem(SESSION_STORAGE_KEY);
        const resumeSessionId = localSessionId || history.latest_session_id;
        if (!resumeSessionId) return;
        try {
          const restored = await fetchSession(resumeSessionId);
          if (restored?.ended) {
            window.localStorage.removeItem(SESSION_STORAGE_KEY);
            return;
          }
          setSession(restored);
          setActivePage(Math.max(0, (restored.story_updates || []).length - 1));
          const firstActive = restored.npc_profiles?.find((item) => item.can_private_chat);
          const nextNpcName = firstActive?.name || "";
          setActiveNpcName(nextNpcName);
          markNpcDmSeen(nextNpcName, restored);
          setShowNpcDialog(false);
          setShowStorySummary(false);
          setPhase("game");
          window.localStorage.setItem(SESSION_STORAGE_KEY, restored.session_id);
        } catch {
          window.localStorage.removeItem(SESSION_STORAGE_KEY);
        }
      })
      .catch((e) => setError(String(e.message || e)));
  }, []);

  const activeNpcProfile = useMemo(
    () => (session?.npc_profiles || []).find((item) => item.name === activeNpcName) || null,
    [session, activeNpcName],
  );

  const dmCountsByNpc = useMemo(() => {
    const counts = {};
    for (const entry of session?.dm_history || []) {
      const speaker = parseDmSpeaker(entry);
      if (!speaker) continue;
      counts[speaker] = (counts[speaker] || 0) + 1;
    }
    return counts;
  }, [session]);

  const unreadDmCounts = useMemo(() => {
    const result = {};
    for (const [name, count] of Object.entries(dmCountsByNpc)) {
      result[name] = Math.max(0, Number(count || 0) - Number(dmSeenCounts[name] || 0));
    }
    return result;
  }, [dmCountsByNpc, dmSeenCounts]);

  const visibleDmHistory = useMemo(() => {
    if (!activeNpcName) return [];
    return (session?.dm_history || []).filter((entry) => parseDmSpeaker(entry) === activeNpcName);
  }, [session, activeNpcName]);

  const markNpcDmSeen = (npcName, targetSession = session) => {
    if (!npcName) return;
    const nextCount = Object.entries(
      (targetSession?.dm_history || []).reduce((acc, entry) => {
        const speaker = parseDmSpeaker(entry);
        if (!speaker) return acc;
        acc[speaker] = (acc[speaker] || 0) + 1;
        return acc;
      }, {}),
    ).find(([name]) => name === npcName)?.[1] || 0;
    setDmSeenCounts((current) => ({ ...current, [npcName]: nextCount }));
  };

  useEffect(() => {
    const counts = dmCountsByNpc || {};
    const previous = lastDmCountsRef.current || {};
    let newestNpc = "";
    for (const [name, count] of Object.entries(counts)) {
      if (Number(count || 0) > Number(previous[name] || 0)) {
        newestNpc = name;
      }
    }
    lastDmCountsRef.current = counts;
    if (!newestNpc) return;
    if (!showNpcDialog || activeNpcName !== newestNpc) {
      setActiveNpcName(newestNpc);
      setShowNpcDialog(true);
      setNpcToast(`${newestNpc} ${"\u53d1\u6765\u4e86\u4e00\u6761\u65b0\u7684\u79c1\u804a"}`);
      window.setTimeout(() => setNpcToast(""), 2800);
    }
  }, [dmCountsByNpc, showNpcDialog, activeNpcName]);

  const syncNpcSelection = (nextSession) => {
    const currentStillUsable = nextSession?.npc_profiles?.find((item) => item.name === activeNpcName && item.can_private_chat);
    if (currentStillUsable) return;
    const nextActive = nextSession?.npc_profiles?.find((item) => item.can_private_chat);
    setActiveNpcName(nextActive?.name || "");
    setShowNpcDialog(false);
  };

  const onSwitchProvider = async (provider) => {
    setLoading(true);
    setError("");
    try {
      const data = await switchModel({ provider });
      setModelsInfo(data);
      setActiveProvider(data.active_provider);
      setHealth(await fetchHealth());
    } catch (e) {
      setError(String(e.message || e));
    } finally {
      setLoading(false);
    }
  };

  const onReset = async () => {
    setConfirmDialog({
      title: "确认一键重开",
      description: "这会结束当前未完成的进程并清空本地会话状态，然后返回主神空间。",
      confirmText: "确认重开",
      tone: "danger",
      loading: false,
      onConfirm: async () => {
        setConfirmDialog((current) => current ? { ...current, loading: true } : current);
        setLoading(true);
        setError("");
        try {
          await resetGame();
          setSession(null);
          setTempStory("");
          setTempDm("");
          setActivePage(0);
          setActiveNpcName("");
          setShowNpcDialog(false);
          setBootProgress([]);
          setShowEventSource(false);
          setShowPowerSystem(false);
          setShowStorySummary(false);
          setShowHistoryDialog(false);
          setHistoryDetail(null);
          setHistoryDetailError("");
          setHistoryNovellaLoading(false);
          setShowSettlementDialog(false);
          setSettlementSnapshot(null);
          setHistoryStatus({ has_history: false, total_runs: 0, latest_session_id: "", recent_runs: [] });
          window.localStorage.removeItem(SESSION_STORAGE_KEY);
          setPhase("gate");
          setConfirmDialog(null);
        } catch (e) {
          setError(String(e.message || e));
          setConfirmDialog(null);
        } finally {
          setLoading(false);
        }
      },
      onCancel: () => setConfirmDialog(null),
    });
  };

  const refreshGateData = async () => {
    const [history, intro, models, healthState] = await Promise.all([
      fetchHistoryStatus(),
      fetchGodSpaceIntro(),
      fetchModels(),
      fetchHealth(),
    ]);
    setHistoryStatus(history);
    setIntroPages(intro.intro_pages?.length ? intro.intro_pages : DEFAULT_INTRO_PAGES_CLEAN);
    setNovels(intro.available_novels || []);
    setModelsInfo(models);
    setHealth(healthState);
    return history;
  };

  const returnToGateAfterSettlement = async (options = {}) => {
    const shouldRefresh = options.refresh !== false;
    window.localStorage.removeItem(SESSION_STORAGE_KEY);
    setSession(null);
    setTempStory("");
    setTempDm("");
    setActivePage(0);
    setActiveNpcName("");
    setShowNpcDialog(false);
    setBootProgress([]);
    setShowEventSource(false);
    setShowPowerSystem(false);
    setShowStorySummary(false);
    setShowSettlementDialog(false);
    setSettlementSnapshot(null);
    if (shouldRefresh) {
      await refreshGateData();
    }
    setPhase("gate");
    setStreamState("");
  };
  const openHistory = async (sessionId, options = {}) => {
    if (!sessionId) return;
    const shouldGenerateNovella = Boolean(options?.generateNovella);
    setShowHistoryDialog(true);
    setHistoryDetail(null);
    setHistoryDetailError("");
    setHistoryNovellaLoading(false);
    setHistoryDetailLoading(true);
    try {
      const data = await fetchHistoryRunDetail(sessionId);
      setHistoryDetail(data);
      if (shouldGenerateNovella && !String(data?.entry?.novella_text || "").trim()) {
        setHistoryNovellaLoading(true);
        const novella = await generateHistoryNovella(sessionId);
        setHistoryDetail((current) =>
          current
            ? { ...current, entry: { ...current.entry, novella_text: novella.novella_text || "" } }
            : current,
        );
        await refreshGateData();
      }
    } catch (e) {
      setHistoryDetailError(String(e.message || e));
    } finally {
      setHistoryDetailLoading(false);
      setHistoryNovellaLoading(false);
    }
  };

  const closeHistory = () => {
    setShowHistoryDialog(false);
    setHistoryDetail(null);
    setHistoryDetailError("");
    setHistoryNovellaLoading(false);
  };

  const onGenerateHistoryNovella = async () => {
    const sessionId = historyDetail?.entry?.session_id;
    if (!sessionId || historyNovellaLoading) return;
    setHistoryNovellaLoading(true);
    setHistoryDetailError("");
    try {
      const data = await generateHistoryNovella(sessionId);
      setHistoryDetail((current) => current ? { ...current, entry: { ...current.entry, novella_text: data.novella_text || "" } } : current);
      await refreshGateData();
    } catch (e) {
      setHistoryDetailError(String(e.message || e));
    } finally {
      setHistoryNovellaLoading(false);
    }
  };

  const openResetConfirm = () => {
    setConfirmDialog({
      title: "确认一键重开",
      description: "这会结束当前未完成的进程并清空本地会话状态，然后返回主神空间。",
      confirmText: "确认重开",
      tone: "danger",
      loading: false,
      onConfirm: async () => {
        setConfirmDialog((current) => current ? { ...current, loading: true } : current);
        setLoading(true);
        setError("");
        try {
          await resetGame();
          setSession(null);
          setTempStory("");
          setTempDm("");
          setActivePage(0);
          setActiveNpcName("");
          setShowNpcDialog(false);
          setBootProgress([]);
          setShowEventSource(false);
          setShowPowerSystem(false);
          setShowStorySummary(false);
          setShowHistoryDialog(false);
          setHistoryDetail(null);
          setHistoryDetailError("");
          setHistoryNovellaLoading(false);
          setShowSettlementDialog(false);
          setSettlementSnapshot(null);
          setHistoryStatus({ has_history: false, total_runs: 0, latest_session_id: "", recent_runs: [] });
          window.localStorage.removeItem(SESSION_STORAGE_KEY);
          setPhase("gate");
          setConfirmDialog(null);
        } catch (e) {
          setError(String(e.message || e));
          setConfirmDialog(null);
        } finally {
          setLoading(false);
        }
      },
      onCancel: () => setConfirmDialog(null),
    });
  };

  const openEndRunConfirm = () => {
    if (!session || loading || session.ended) return;
    setConfirmDialog({
      title: "确认直接结算",
      description: "系统会按当前进度立刻结算本局，并先展示结算总结，再由你决定返回主神空间。",
      confirmText: "确认结算",
      tone: "default",
      loading: false,
      onConfirm: async () => {
        setConfirmDialog((current) => current ? { ...current, loading: true } : current);
        setLoading(true);
        setError("");
        try {
          const data = await endCurrentRun(session.session_id);
          setSession(data.session);
          syncNpcSelection(data.session);
          setActivePage(Math.max(0, (data.session.story_updates || []).length - 1));
          setShowNpcDialog(false);
          setShowStorySummary(false);
          setConfirmDialog(null);
          await openSettlementDialog(data.session, { summary: data.summary, rewards: data.rewards });
        } catch (e) {
          setError(String(e.message || e));
          setConfirmDialog(null);
        } finally {
          setLoading(false);
        }
      },
      onCancel: () => setConfirmDialog(null),
    });
  };

  const openSettlementDialog = async (endedSession, payload = {}) => {
    if (!endedSession) return;
    const history = await refreshGateData();
    const matched = (history?.recent_runs || []).find((item) => item.session_id === endedSession.session_id) || null;
    const rewards = payload.rewards || null;
    const derivedRunModeLabel = endedSession.run_mode === "fixed" ? "固定模式" : "自由模式";
    const derivedOutcomeLabel = endedSession.outcome ? String(endedSession.outcome) : "本轮已结束";
    const derivedGradeLabel = rewards?.grade_label || "本局结算";
    const derivedRewardsText = rewards
      ? `评级 ${rewards.grade}（${rewards.grade_label}） / 奖励点数 ${rewards.points}${rewards.unlocked?.length ? ` / 解锁：${rewards.unlocked.join("、")}` : ""}`
      : "";
    setSettlementSnapshot({
      sessionId: endedSession.session_id,
      title: pickReadableText(matched?.title, endedSession.novel_id, "当前世界"),
      eventName: pickReadableText(matched?.event_name, endedSession.current_event_name),
      runModeLabel: pickReadableText(derivedRunModeLabel, matched?.run_mode_label),
      outcomeLabel: pickReadableText(derivedOutcomeLabel, matched?.outcome_label),
      grade: matched?.grade || rewards?.grade || "C",
      gradeLabel: pickReadableText(derivedGradeLabel, matched?.grade_label),
      turnCount: matched?.turn_count || endedSession.turn_count || 0,
      mainProgress: matched?.main_progress || endedSession.quests?.main_progress || 0,
      hiddenProgress: matched?.hidden_progress || endedSession.quests?.hidden_progress || 0,
      summary: pickReadableText(payload.summary, endedSession.settlement_brief, matched?.settlement_brief, matched?.summary),
      rewardsText: pickReadableText(derivedRewardsText, matched?.rewards_text),
    });
    setShowSettlementDialog(true);
    setStreamState("");
  };


  const loadNovelChapterPage = async (novelId, chapterId, targetPage = 1, pageSize = 1600) => {
    setReaderLoading(true);
    setReaderError("");
    try {
      const data = await fetchNovelChapterPage(novelId, chapterId, targetPage, pageSize);
      setReaderChapterId(data.chapter_id || "");
      setReaderChapterTitle(data.chapter_title || "");
      setReaderPage(data.page || 1);
      setReaderTotalPages(data.total_pages || 1);
      setReaderText(data.content || data.text || "");
    } catch (e) {
      setReaderError(String(e.message || e));
    } finally {
      setReaderLoading(false);
    }
  };

  const openNovelReader = async (novel) => {
    if (!novel?.novel_id) return;
    setShowNovelReader(true);
    setReaderNovelId(novel.novel_id);
    setReaderNovelTitle(novel.title || novel.novel_id);
    setReaderError("");
    setReaderLoading(true);
    try {
      const index = await fetchNovelChapters(novel.novel_id);
      const chapters = index.chapters || [];
      setReaderChapters(chapters);
      const firstChapterId = chapters[0]?.chapter_id || "";
      if (firstChapterId) {
        await loadNovelChapterPage(novel.novel_id, firstChapterId, 1);
      } else {
        setReaderChapterId("");
        setReaderChapterTitle("");
        setReaderText("当前小说没有可浏览章节。");
        setReaderPage(1);
        setReaderTotalPages(1);
      }
    } catch (e) {
      setReaderError(String(e.message || e));
      setReaderText("");
    } finally {
      setReaderLoading(false);
    }
  };

  const closeNovelReader = () => {
    setShowNovelReader(false);
    setReaderError("");
  };

  const onSelectReaderChapter = async (nextChapterId) => {
    if (!readerNovelId || !nextChapterId) return;
    await loadNovelChapterPage(readerNovelId, nextChapterId, 1);
  };

  const onReaderPrevPage = async () => {
    if (!readerNovelId || !readerChapterId || readerPage <= 1) return;
    await loadNovelChapterPage(readerNovelId, readerChapterId, readerPage - 1);
  };

  const onReaderNextPage = async () => {
    if (!readerNovelId || !readerChapterId || readerPage >= readerTotalPages) return;
    await loadNovelChapterPage(readerNovelId, readerChapterId, readerPage + 1);
  };

  const currentReaderChapterIndex = readerChapters.findIndex((item) => item.chapter_id === readerChapterId);

  const onReaderPrevChapter = async () => {
    if (!readerNovelId || currentReaderChapterIndex <= 0) return;
    const prevChapter = readerChapters[currentReaderChapterIndex - 1];
    if (!prevChapter?.chapter_id) return;
    await loadNovelChapterPage(readerNovelId, prevChapter.chapter_id, 1);
  };

  const onReaderNextChapter = async () => {
    if (!readerNovelId || currentReaderChapterIndex < 0 || currentReaderChapterIndex >= readerChapters.length - 1) return;
    const nextChapter = readerChapters[currentReaderChapterIndex + 1];
    if (!nextChapter?.chapter_id) return;
    await loadNovelChapterPage(readerNovelId, nextChapter.chapter_id, 1);
  };

  const onDeleteKnowledge = async (novelId) => {
    if (!novelId) return;
    setLoading(true);
    setError("");
    try {
      await deleteKnowledge(novelId);
      await refreshGateData();
    } catch (e) {
      setError(String(e.message || e));
    } finally {
      setLoading(false);
    }
  };

  const onEndRun = async () => {
    if (!session || loading || session.ended) return;
    const confirmed = window.confirm("将按当前进度直接结算并结束本轮，确认继续吗？");
    if (!confirmed) return;
    setLoading(true);
    setError("");
    try {
      const data = await endCurrentRun(session.session_id);
      setSession(data.session);
      syncNpcSelection(data.session);
      setActivePage(Math.max(0, (data.session.story_updates || []).length - 1));
      setShowNpcDialog(false);
      setShowStorySummary(false);
      await openSettlementDialog(data.session, { summary: data.summary, rewards: data.rewards });
    } catch (e) {
      setError(String(e.message || e));
    } finally {
      setLoading(false);
    }
  };

  const startRun = async () => {
    setLoading(true);
    setError("");
    setBootProgress([]);
    setPhase("boot");
    try {
      await streamStartRandomGame(
        { run_mode: runMode, novel_id: selectedNovelId || undefined },
        (event) => {
        if (event.type === "stage") {
          setBootProgress((prev) => [...prev, event]);
          setStreamState(event.message);
        }
        if (event.type === "done") {
          setSession(event.session);
          setActivePage(Math.max(0, (event.session.story_updates || []).length - 1));
          const firstActive = event.session.npc_profiles?.find((item) => item.can_private_chat);
          setActiveNpcName(firstActive?.name || "");
          setShowNpcDialog(false);
          setShowEventSource(false);
          setShowPowerSystem(false);
          setShowStorySummary(false);
          window.localStorage.setItem(SESSION_STORAGE_KEY, event.session.session_id);
          setStreamState("");
          setPhase("game");
        }
        },
      );
    } catch (e) {
      setError(String(e.message || e));
      setPhase("gate");
      setStreamState("");
    } finally {
      setLoading(false);
    }
  };

  const onAction = async (actionText) => {
    if (!session) return;
    setLoading(true);
    setStreamState("正在裁定动作...");
    setTempStory("");
    setError("");
    let finalSession = null;
    try {
      await streamAction({ session_id: session.session_id, action: actionText }, (event) => {
        if (event.type === "status") setStreamState(event.message);
        if (event.type === "story-chunk") setTempStory((prev) => prev + event.content);
        if (event.type === "rejected") {
          setSession(event.session);
          syncNpcSelection(event.session);
          window.localStorage.setItem(SESSION_STORAGE_KEY, event.session.session_id);
          setShowStorySummary(false);
          setTempStory("");
          setStreamState("");
        }
        if (event.type === "done") {
          finalSession = event.session;
          setSession(event.session);
          syncNpcSelection(event.session);
          window.localStorage.setItem(SESSION_STORAGE_KEY, event.session.session_id);
          setActivePage(Math.max(0, (event.session.story_updates || []).length - 1));
          setShowStorySummary(false);
          setTempStory("");
          setStreamState("");
        }
      });
      if (finalSession?.ended) {
        await openSettlementDialog(finalSession);
      }
    } catch (e) {
      setError(String(e.message || e));
      setTempStory("");
      setStreamState("");
    } finally {
      setLoading(false);
    }
  };

  const onNpcChat = async ({ npc_name, message }) => {
    if (!session) return;
    setLoading(true);
    setStreamState("正在与 " + npc_name + " 私聊...");
    setTempDm("");
    setError("");
    try {
      await streamNpcChat({ session_id: session.session_id, npc_name, message }, (event) => {
        if (event.type === "dm-chunk") setTempDm((prev) => prev + event.reply);
        if (event.type === "done") {
          setSession(event.session);
          markNpcDmSeen(npc_name, event.session);
          syncNpcSelection(event.session);
          window.localStorage.setItem(SESSION_STORAGE_KEY, event.session.session_id);
          setTempDm("");
          setStreamState("");
        }
      });
    } catch (e) {
      setError(String(e.message || e));
      setTempDm("");
      setStreamState("");
    } finally {
      setLoading(false);
    }
  };

  const onGroupChat = async (text) => {
    if (!session) return;
    setLoading(true);
    setStreamState("正在发送群聊消息...");
    setError("");
    try {
      await streamGroupChat({ session_id: session.session_id, message: text }, (event) => {
        if (event.type === "done") {
          setSession(event.session);
          syncNpcSelection(event.session);
          window.localStorage.setItem(SESSION_STORAGE_KEY, event.session.session_id);
          setStreamState("");
        }
      });
    } catch (e) {
      setError(String(e.message || e));
      setStreamState("");
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="app-root">
      <div className="app-toolbar">
        <div className="toolbar-title">无限穿越</div>
        <div className="toolbar-center">{streamState || (phase === "game" ? "主神空间行动中" : "等待进入")}</div>
        <div className="toolbar-actions">
          <label className="toolbar-field">
            <span>模型</span>
            <select value={activeProvider} onChange={(e) => onSwitchProvider(e.target.value)} disabled={loading}>
              {(modelsInfo?.providers || []).map((provider) => (
                <option key={provider.name} value={provider.name}>
                  {provider.name}
                </option>
              ))}
            </select>
          </label>
          {phase === "game" && session ? (
            <button type="button" onClick={openEndRunConfirm} disabled={loading || session.ended}>
              直接结算
            </button>
          ) : null}
          <button type="button" onClick={openResetConfirm} disabled={loading}>
            一键重开
          </button>
        </div>
      </div>

      {error ? <div className="error-strip">{error}</div> : null}

      {phase === "gate" ? (
        <EntryScreenClean
          introPages={introPages}
          introIndex={introIndex}
          setIntroIndex={setIntroIndex}
          novels={novels}
          selectedNovelId={selectedNovelId}
          setSelectedNovelId={setSelectedNovelId}
          historyStatus={historyStatus}
          modelsInfo={modelsInfo}
          health={health}
          loading={loading}
          runMode={runMode}
          setRunMode={setRunMode}
          onEnter={startRun}
          onDeleteKnowledge={onDeleteKnowledge}
          onOpenHistory={openHistory}
          onOpenNovelReader={openNovelReader}
        />
      ) : null}

      {phase === "boot" ? <BootScreen progressEvents={bootProgress} loading={loading} /> : null}

      {npcToast ? <div className="npc-toast">{npcToast}</div> : null}

      {phase === "game" && session ? (
        <div className="workspace-layout">
          <aside className="left-rail">
            <CharacterRail
              profiles={session.npc_profiles}
              activeName={showNpcDialog ? activeNpcName : ""}
              unreadCounts={unreadDmCounts}
              onPick={(name) => {
                setActiveNpcName(name);
                setShowNpcDialog(true);
              }}
            />
            <section className="panel-block utility-panel">
              <div className="panel-label">查看资料</div>
              <div className="utility-actions">
                <button type="button" className="text-button" onClick={() => setShowPowerSystem(true)} disabled={!sanitizeUiText(session.power_brief)}>
                  查看力量体系
                </button>
                <button type="button" className="text-button" onClick={() => setShowEventSource(true)} disabled={!session.event_source_blocks?.length}>
                  查看生成该事件的原文
                </button>
              </div>
            </section>
            <SessionMeta session={session} />
          </aside>

          <main className="main-column">
            <StoryStage
              pages={session.story_updates || []}
              summaries={session.story_summaries || []}
              activePage={activePage}
              tempStory={tempStory}
              showSummary={showStorySummary}
              onToggleSummary={() => setShowStorySummary((value) => !value)}
              onPrev={() => setActivePage((value) => Math.max(0, value - 1))}
              onNext={() => setActivePage((value) => Math.min((session.story_updates || []).length - 1, value + 1))}
              hasEventSource={Boolean(session.event_source_blocks?.length)}
              onOpenEventSource={() => setShowEventSource(true)}
              session={session}
            />
            <div className="story-secondary-actions">
              <button type="button" className="text-button" onClick={() => setShowStorySummary((value) => !value)} disabled={!sanitizeUiText((session.story_summaries || [])[activePage] || "")}>
                {showStorySummary ? "查看正文" : "查看总结"}
              </button>
              <button type="button" className="text-button" onClick={() => setShowEventSource(true)} disabled={!session.event_source_blocks?.length}>
                查看生成该事件的原文
              </button>
            </div>
            <div className="bottom-grid">
              <section className="panel-block">
                <div className="panel-label">{"\u63a8\u8350\u884c\u52a8"}</div>
                <ActionPanel
                  disabled={loading || session.ended}
                  suggestions={session.suggested_actions}
                  onSubmit={onAction}
                  allowCustomInput={session.run_mode !== "fixed"}
                />
              </section>
              <ResultPanel title={"\u884c\u52a8\u7ed3\u679c"} items={(session.action_results || []).slice(-5)} emptyText={"\u672c\u8f6e\u8fd8\u6ca1\u6709\u884c\u52a8\u7ed3\u679c\u3002"} />
              <ResultPanel title={"NPC \u52a8\u5411"} items={(session.npc_results || []).slice(-6)} emptyText={"\u5f53\u524d\u6ca1\u6709\u65b0\u7684 NPC \u52a8\u5411\u3002"} />
            </div>
          </main>

          <aside className="chat-rail">
            <section className="panel-block chat-panel">
              <div className="panel-label">{"\u7fa4\u804a\u9891\u9053"}</div>
              <div className="group-log">
                {(session.group_messages || []).map((message, index) => (
                  <p key={index}>
                    <strong>{message.speaker}</strong>
                    <span>{message.content}</span>
                  </p>
                ))}
              </div>
              <GroupChatPanel disabled={loading || session.ended} onSend={onGroupChat} />
            </section>
          </aside>

          {showNpcDialog ? (
            <NpcDialog
              profile={activeNpcProfile}
              dmHistory={visibleDmHistory}
              tempDm={tempDm}
              disabled={loading || session.ended}
              onClose={() => {
                markNpcDmSeen(activeNpcName);
                setShowNpcDialog(false);
                setTempDm("");
              }}
              onSend={onNpcChat}
            />
          ) : null}
          <EventSourceDialog title={session.event_source_title} blocks={showEventSource ? session.event_source_blocks : []} onClose={() => setShowEventSource(false)} />
          <PowerSystemDialog text={showPowerSystem ? session.power_brief : ""} onClose={() => setShowPowerSystem(false)} />
          <SettlementDialog visible={showSettlementDialog} snapshot={settlementSnapshot} onConfirm={() => returnToGateAfterSettlement({ refresh: false })} />
        </div>
      ) : null}
      <HistoryRunDialog
        visible={showHistoryDialog}
        loading={historyDetailLoading}
        error={historyDetailError}
        detail={historyDetail}
        novellaLoading={historyNovellaLoading}
        onClose={closeHistory}
        onGenerateNovella={onGenerateHistoryNovella}
      />
      <ConfirmDialog
        visible={Boolean(confirmDialog)}
        title={confirmDialog?.title}
        description={confirmDialog?.description}
        confirmText={confirmDialog?.confirmText}
        cancelText={confirmDialog?.cancelText}
        tone={confirmDialog?.tone}
        loading={Boolean(confirmDialog?.loading)}
        onConfirm={confirmDialog?.onConfirm}
        onCancel={confirmDialog?.onCancel || (() => setConfirmDialog(null))}
      />
      <NovelReaderDialog
        visible={showNovelReader}
        loading={readerLoading}
        error={readerError}
        novelTitle={readerNovelTitle}
        chapters={readerChapters}
        chapterId={readerChapterId}
        chapterTitle={readerChapterTitle}
        page={readerPage}
        totalPages={readerTotalPages}
        text={readerText}
        onClose={closeNovelReader}
        onSelectChapter={onSelectReaderChapter}
        onPrevChapter={onReaderPrevChapter}
        onNextChapter={onReaderNextChapter}
        onPrevPage={onReaderPrevPage}
        onNextPage={onReaderNextPage}
        hasPrevChapter={currentReaderChapterIndex > 0}
        hasNextChapter={currentReaderChapterIndex >= 0 && currentReaderChapterIndex < readerChapters.length - 1}
      />
    </div>
  );
}










