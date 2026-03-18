# Limitless World Agent

这是一个把小说知识库、RAG 检索、剧情裁定和 NPC 互动结合起来的文字冒险项目。玩家会以“外来者”的身份进入小说世界，在固定模式或自由模式中推进剧情、与 NPC 互动、触发私聊、完成主线与隐藏目标。

项目由两部分组成：

- `backend/`：FastAPI 后端，负责知识库加载、剧情生成、游戏流程编排、NPC 互动和模型调用
- `frontend/`：React + Vite 前端，负责游戏界面、会话展示、任务与局势面板、小说原文查看等

相关说明文档：

- [docs/GAME_FLOW.md](/D:/develop/limitless-world-agent/docs/GAME_FLOW.md)
- [docs/KNOWLEDGE_BASE.md](/D:/develop/limitless-world-agent/docs/KNOWLEDGE_BASE.md)

## 界面预览

### 世界选择页

![世界选择页](docs/images/world-select.png)

### 游戏进行页

![游戏进行页](docs/images/gameplay.png)

## 当前支持的小说

目前仓库中的 `book/` 目录已提供这些小说原文，可直接构建知识库并游玩：

- 《不死不灭》
- 《吞噬星空》
- 《幽冥仙途》
- 《斗破苍穹》
- 《斗罗大陆》
- 《诡秘之主》
- 《道诡异仙》

如果你想加入新的小说，也可以把新的 `.txt` 原文放入 `book/` 后按下文步骤重新构建知识库。

## 部署

### 1. 启动后端

Windows：

```bash
cd backend
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python run_dev.py --port 8000
```

macOS：

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

后端默认地址：

- `http://127.0.0.1:8000`
- 健康检查：`http://127.0.0.1:8000/health`

说明：`backend/run_dev.py` 更偏向 Windows，本项目在 macOS 下更推荐直接使用 `uvicorn` 启动。

### 2. 启动前端

Windows / macOS：

```bash
cd frontend
npm install
npm run dev
```

前端默认地址：

- `http://127.0.0.1:5173`

### 3. 配置模型

仓库提交的是示例配置文件：

- `backend/app/config/models.example.json`

首次部署时请先复制为本地配置文件：

Windows：

```bash
copy backend\app\config\models.example.json backend\app\config\models.json
```

macOS：

```bash
cp backend/app/config/models.example.json backend/app/config/models.json
```

然后编辑 `backend/app/config/models.json`，填写你实际要使用的 provider、model、base_url 和鉴权方式。

当前已经预置了常见在线模型和本地模型示例，包括：

- OpenAI 兼容接口 provider
- DeepSeek / GLM / Gemini 等在线模型
- `local_openai`，适配 LM Studio 等本地 OpenAI 兼容服务
- `ollama_local`，适配本地 Ollama 的 OpenAI 兼容接口

建议：

- 不要把真实 API Key 提交到 GitHub
- `models.json` 只保留在本地使用
- 构建知识库时优先使用 `Gemini Flash`

## 生成知识库

### 1. 原文目录

小说原文统一放在仓库根目录：

- `book/*.txt`

知识库构建脚本：

- `backend/scripts/rebuild_knowledge.py`

生成产物位于：

- `backend/app/data/rebuild_artifacts/<novel_id>/knowledge.json`
- `backend/app/data/rebuild_artifacts/<novel_id>/knowledge.db`

中间产物通常包括：

- `chunk_summaries.ndjson`
- `condensed.json`
- `synthesis.json`

### 2. 构建单本小说

Windows：

```bash
cd backend
.venv\Scripts\activate
python -m scripts.rebuild_knowledge --book "D:\develop\limitless-world-agent\book\诡秘之主.txt"
```

macOS：

```bash
cd backend
source .venv/bin/activate
python -m scripts.rebuild_knowledge --book "/path/to/limitless-world-agent/book/诡秘之主.txt"
```

### 3. 构建 `book/` 下全部小说

Windows：

```bash
cd backend
.venv\Scripts\activate
python -m scripts.rebuild_knowledge --all
```

macOS：

```bash
cd backend
source .venv/bin/activate
python -m scripts.rebuild_knowledge --all
```

### 4. 已有 chunk summaries 时继续构建

如果你已经准备好了 `chunk_summaries.ndjson`，可以从中间产物继续生成后续文件：

```bash
cd backend
python -m scripts.rebuild_knowledge --from-chunks "backend/app/data/rebuild_artifacts/<novel_id>"
```

批量处理：

```bash
cd backend
python -m scripts.rebuild_knowledge --all-from-chunks
```

### 5. 推荐模型

构建知识库时，建议优先使用 `Gemini Flash`。它通常更适合长文本分段总结、chunk 摘要和知识提炼，速度与成本也更适合知识库构建场景。

示例：

```bash
cd backend
python -m scripts.rebuild_knowledge --book "/path/to/novel.txt" --provider gemini --model gemini-3-flash-preview
```

### 6. 新增自己的小说

如果你想增加新的小说，按这个流程操作即可：

1. 准备一份 UTF-8 编码的 `.txt` 原文
2. 放入仓库根目录的 `book/`
3. 运行 `rebuild_knowledge` 为这本书生成知识库
4. 确认 `backend/app/data/rebuild_artifacts/<novel_id>/` 下已生成 `knowledge.json` 和 `knowledge.db`
5. 启动后端与前端后，在主页面选择对应小说开始游戏

建议：

- 文件名尽量直接使用小说名，便于识别
- 文本过长时可适当调整 `--chapters-per-chunk`、`--max-chars-per-chunk`
- 如果你只想重跑后半段流程，可以使用 `--from-chunks`

## 开始游戏

启动前后端并准备好模型配置、知识库后，就可以开始游戏。

主要接口包括：

- `POST /api/game/start`
- `POST /api/game/start-random`
- `POST /api/game/start-random-stream`
- `POST /api/game/action`
- `POST /api/game/action-stream`
- `POST /api/game/chat-stream`
- `POST /api/game/group-chat-stream`

常见体验流程：

1. 启动后端
2. 启动前端
3. 选择模型 provider / model
4. 选择小说
5. 进入固定模式或自由模式
6. 通过行动、群聊、私聊推进剧情

## 目录说明

- `backend/app/main.py`：FastAPI 入口与 API 路由
- `backend/app/services/game_runtime/`：游戏流程编排与运行时逻辑
- `backend/app/services/skills/`：各类技能模块，如事件检索、私聊、群聊、NPC 讨论等
- `backend/app/services/rag.py`：RAG 检索实现
- `backend/scripts/rebuild_knowledge.py`：知识库构建脚本
- `backend/app/data/rebuild_artifacts/`：知识库构建产物
- `book/`：小说原文目录
- `docs/GAME_FLOW.md`：游戏流程说明
- `docs/KNOWLEDGE_BASE.md`：知识库说明

## 说明

- `backend/app/config/models.json` 不应提交到 GitHub
- 提交仓库时建议提交 `models.example.json`，不要提交真实密钥
- `knowledge.json` / `knowledge.db` 可以作为分发产物提交，但请自行评估体积与版权问题
- 本项目核心逻辑可运行于 Windows 和 macOS，但开发脚本体验目前更偏 Windows
