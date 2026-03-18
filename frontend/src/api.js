const API_BASE = import.meta.env.VITE_API_BASE || "http://127.0.0.1:8000";

async function request(path, options = {}) {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options
  });
  if (!res.ok) throw new Error((await res.text()) || "request failed");
  return res.json();
}

async function streamRequest(path, payload, onEvent) {
  const res = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: payload ? JSON.stringify(payload) : undefined
  });
  if (!res.ok) throw new Error((await res.text()) || "stream request failed");
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split("\n");
    buffer = parts.pop() || "";
    for (const line of parts) {
      if (!line.trim()) continue;
      onEvent(JSON.parse(line));
    }
  }
  if (buffer.trim()) onEvent(JSON.parse(buffer));
}

export const fetchHealth = () => request("/health");
export const fetchHistoryStatus = () => request("/api/history/status");
export const fetchHistoryRunDetail = (sessionId) => request(`/api/history/run/${encodeURIComponent(sessionId)}`);
export const generateHistoryNovella = (sessionId) => request(`/api/history/run/${encodeURIComponent(sessionId)}/novella`, { method: "POST" });
export const fetchGodSpaceIntro = () => request("/api/godspace/intro");
export const fetchModels = () => request("/api/models");
export const fetchSession = (sessionId) => request(`/api/game/session/${sessionId}`);
export const deleteKnowledge = (novelId) => request(`/api/knowledge/${novelId}`, { method: "DELETE" });
export const fetchNovelChapters = (novelId) => request(`/api/novels/${encodeURIComponent(novelId)}/chapters`);
export const fetchNovelChapterPage = (novelId, chapterId, page = 1, pageSize = 1600) =>
  request(
    `/api/novels/${encodeURIComponent(novelId)}/chapter-page?chapter_id=${encodeURIComponent(chapterId || "")}&page=${page}&page_size=${pageSize}`,
  );
export const switchModel = (payload) => request("/api/models/switch", { method: "POST", body: JSON.stringify(payload) });
export const startRandomGame = () => request("/api/game/start-random", { method: "POST" });
export const streamStartRandomGame = (payload, onEvent) => streamRequest("/api/game/start-random-stream", payload, onEvent);
export const resetGame = () => request("/api/game/reset", { method: "POST" });
export const endCurrentRun = (sessionId) => request(`/api/game/end/${sessionId}`, { method: "POST" });
export const streamAction = (payload, onEvent) => streamRequest("/api/game/action-stream", payload, onEvent);
export const streamNpcChat = (payload, onEvent) => streamRequest("/api/game/chat-stream", payload, onEvent);
export const streamGroupChat = (payload, onEvent) => streamRequest("/api/game/group-chat-stream", payload, onEvent);
