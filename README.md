# Limitless World Agent

一个基于小说知识库的互动剧情游戏项目。系统会先把小说原文加工成结构化知识库和 RAG 检索索引，再在运行时通过事件选择、行动裁定、NPC 对话和剧情推进，把玩家投放到小说世界里的关键节点中进行游玩。

项目当前主要包含两部分：

- `backend/`：FastAPI 后端、知识库构建脚本、游戏运行时、RAG、NPC 与剧情逻辑
- `frontend/`：React + Vite 前端，用于开始游戏、执行行动、查看剧情和与 NPC 交互

更多说明可见：

- [docs/GAME_FLOW.md](./docs/GAME_FLOW.md)
- [docs/KNOWLEDGE_BASE.md](./docs/KNOWLEDGE_BASE.md)

## 1. 如何部署

### 1.1 启动后端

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

如果你在 Windows 上也更习惯直接用 `uvicorn`，也可以：

```bash
cd backend
.venv\Scripts\activate
uvicorn app.main:app --reload --port 8000
```

### 1.2 启动前端

Windows / macOS：

```bash
cd frontend
npm install
npm run dev
```

前端默认地址通常是：

- `http://127.0.0.1:5173`

### 1.3 模型配置

模型配置文件：

- `backend/app/config/models.example.json`
- `backend/app/config/models.json`

首次部署时，先从示例文件复制一份本地配置：

Windows：

```bash
copy backend\app\config\models.example.json backend\app\config\models.json
```

macOS：

```bash
cp backend/app/config/models.example.json backend/app/config/models.json
```

然后再编辑 `backend/app/config/models.json`，选择你要使用的 provider / model。

当前支持：

- 远程 OpenAI 兼容 provider
- DeepSeek / GLM / Kimi / Claude / Gemini
- 本地 OpenAI 兼容服务
- 本地 Ollama OpenAI 兼容接口

如果使用本地模型，直接修改 `models.json` 里对应 provider 的 `base_url` 和 `model` 即可。常见示例：

- `local_openai`：适合 LM Studio 这类本地 OpenAI 兼容服务
- `ollama_local`：适合本地 Ollama 的 OpenAI 兼容接口

建议把远程模型的 `api_key` 留空，通过环境变量提供真实 key，不要把密钥提交到 GitHub。

知识库构建时，建议优先使用 `Gemini Flash` 这类响应快、长上下文成本更合适的模型。这个项目的知识库重建会连续执行 chunk 摘要、condensed 聚合和全局 synthesis，多轮调用下来更适合用速度快、稳定性高的模型；如果只是为了重建小说知识库，`gemini` provider 通常会比偏慢的大模型更合适。

## 2. 如何生成知识库

### 2.1 默认小说目录

小说原文放在：

- `book/*.txt`

知识库构建脚本在：

- `backend/scripts/rebuild_knowledge.py`

生成产物会落在：

- `backend/app/data/rebuild_artifacts/<novel_id>/chunk_summaries.ndjson`
- `backend/app/data/rebuild_artifacts/<novel_id>/condensed.json`
- `backend/app/data/rebuild_artifacts/<novel_id>/synthesis.json`
- `backend/app/data/rebuild_artifacts/<novel_id>/knowledge.json`
- `backend/app/data/rebuild_artifacts/<novel_id>/knowledge.db`

建议：

- 构建知识库时优先使用 `Gemini Flash`
- 游玩运行时再按你的偏好切换到其他模型

### 2.2 构建单本小说

Windows：

```bash
cd backend
.venv\Scripts\activate
python -m scripts.rebuild_knowledge --book "D:\develop\limitless-world-agent\book\斗罗大陆.txt"
```

macOS：

```bash
cd backend
source .venv/bin/activate
python -m scripts.rebuild_knowledge --book "/path/to/limitless-world-agent/book/斗罗大陆.txt"
```

### 2.3 构建 `book` 下的全部小说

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

### 2.4 只基于现有 chunk summaries 重建

当 `chunk_summaries.ndjson` 已经存在，但你想重新生成 `condensed / synthesis / knowledge` 时，可以使用：

Windows / macOS：

```bash
cd backend
python -m scripts.rebuild_knowledge --from-chunks "backend/app/data/rebuild_artifacts/douluodalu"
```

或者：

```bash
cd backend
python -m scripts.rebuild_knowledge --all-from-chunks
```

### 2.5 构建时临时指定模型

Windows：

```bash
cd backend
.venv\Scripts\activate
python -m scripts.rebuild_knowledge --book "D:\path\to\novel.txt" --provider local_openai --model qwen2.5-14b-instruct
```

macOS：

```bash
cd backend
source .venv/bin/activate
python -m scripts.rebuild_knowledge --book "/path/to/novel.txt" --provider local_openai --model qwen2.5-14b-instruct
```

常用参数：

- `--target-words`：控制 condensed 目标长度，默认 `30000`
- `--chapters-per-chunk`：每个 chunk 合并多少章，默认 `8`
- `--max-chars-per-chunk`：每个 chunk 的最大字符数，默认 `18000`
- `--max-workers`：并行摘要线程数，默认 `2`

如果你不确定用什么模型来跑知识库构建，优先试这个组合：

```bash
python -m scripts.rebuild_knowledge --book "/path/to/novel.txt" --provider gemini --model gemini-3-flash-preview
```

## 3. 如果要新增自己的小说

推荐按下面流程操作：

1. 准备一个 UTF-8 编码的 `.txt` 小说文件。
2. 把文件放进 `book/`。
3. 运行知识库构建命令。

Windows：

```bash
cd backend
.venv\Scripts\activate
python -m scripts.rebuild_knowledge --book "D:\develop\limitless-world-agent\book\你的小说.txt"
```

macOS：

```bash
cd backend
source .venv/bin/activate
python -m scripts.rebuild_knowledge --book "/path/to/limitless-world-agent/book/你的小说.txt"
```

4. 构建成功后，确认 `backend/app/data/rebuild_artifacts/<novel_id>/` 下已经生成 `knowledge.json` 和 `knowledge.db`。
5. 重启后端，让运行时重新加载最新知识库。
6. 打开前端开始游戏。

补充说明：

- `novel_id` 是由文件名转换而来，规则是“文件名转小写，并把空格替换成下划线”
- 如果原文特别长，优先调小 `--chapters-per-chunk` 或 `--max-chars-per-chunk`，这样更不容易超时
- 如果只是第二阶段出问题，但第一阶段 chunk 已经成功，可以直接用 `--from-chunks` 修复，不用从头再跑
- 当前项目核心逻辑可在 Windows 和 macOS 运行，但 `backend/run_dev.py` 的端口清理逻辑更偏 Windows；macOS 下更推荐直接用 `uvicorn`

## 4. 如何开始游戏

完成后端、前端和至少一本小说知识库后：

1. 打开前端页面。
2. 选择模型 provider / model。
3. 开始一局新游戏。
4. 系统会从已加载的小说知识库里选择一个事件节点，生成玩家身份、任务和开场剧情。
5. 之后你可以：

- 执行行动
- 和单个 NPC 私聊
- 在公共频道群聊
- 查看任务、局势和剧情推进

常用接口，如果你需要自己调试：

- `POST /api/game/start`
- `POST /api/game/start-random`
- `POST /api/game/start-random-stream`
- `POST /api/game/action`
- `POST /api/game/action-stream`
- `POST /api/game/chat-stream`
- `POST /api/game/group-chat-stream`

## 5. 目录说明

- `backend/app/main.py`：FastAPI API 入口
- `backend/app/services/game_runtime/`：游戏运行时编排、开局、行动、结算
- `backend/app/services/skills/`：事件检索、NPC 私聊、群聊、玩家身份等技能
- `backend/app/services/rag.py`：小说知识检索
- `backend/scripts/rebuild_knowledge.py`：知识库重建脚本
- `backend/app/data/rebuild_artifacts/`：知识库构建产物
- `docs/GAME_FLOW.md`：游戏流程说明
- `docs/KNOWLEDGE_BASE.md`：知识库构建说明

## 6. 常见问题

### 6.1 前端能打开，但没有游戏内容

先检查：

- 后端是否正常启动
- `GET /health` 是否返回 `ok`
- 是否已经生成至少一本小说知识库

### 6.2 知识库构建很慢或超时

优先尝试：

- 换响应更快的模型
- 降低 `--chapters-per-chunk`
- 降低 `--max-chars-per-chunk`
- 降低 `--max-workers`

### 6.3 构建失败但已经生成了 chunk summaries

直接走修复路径：

```bash
cd backend
.venv\Scripts\activate
python -m scripts.rebuild_knowledge --from-chunks "<artifact_dir>"
```
