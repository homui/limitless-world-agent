# 知识库构建说明

本文档说明当前项目的知识库是如何从小说原文构建出来的，包括输入、分块、摘要、全书综合、结构化对象生成、RAG 层索引，以及数据库导出。

## 1. 总体目标

项目不会直接把整本小说原文塞进运行时，而是先把原文构建为结构化知识库，再用于：

- 开局事件选择
- 事件窗口与历史图推进
- RAG 检索
- NPC 档案生成
- 玩家身份生成
- 动作裁定和剧情生成

最终运行时依赖的核心对象是：

- `NovelKnowledge`

其定义在：

- `backend/app/models/schemas.py`

## 2. 输入与产物

### 2.1 输入

主要输入是 `book/*.txt` 下的小说原文文件。

### 2.2 主要输出目录

知识库构建产物默认写到：

- `backend/app/data/rebuild_artifacts/<novel_id>/`

典型文件包括：

- `chunk_summaries.ndjson`
- `condensed.json`
- `synthesis.json`
- `knowledge.json`
- `knowledge.db`

## 3. 常用构建入口

### 3.1 CLI 重建脚本

主入口脚本：

- `backend/scripts/rebuild_knowledge.py`

常见用法：

```bash
cd backend
python -m scripts.rebuild_knowledge --book "D:\develop\limitless-world-agent\book\诡秘之主.txt"
```

```bash
cd backend
python -m scripts.rebuild_knowledge --all
```

从已有 `chunk_summaries.ndjson` 重新修复知识库：

```bash
cd backend
python -m scripts.rebuild_knowledge --from-chunks 斗罗大陆
```

或：

```bash
cd backend
python -m scripts.rebuild_knowledge --all-from-chunks
```

### 3.2 运行时 API 预处理入口

还提供了 API 方式的预处理：

- `POST /api/preprocess`
- `POST /api/preprocess/default-book`

路由在：

- `backend/app/main.py`

这些接口内部同样会调用预处理管线，然后把知识库 preload 到运行时。

## 4. 预处理总流程

### 4.1 入口模块

预处理的导出入口在：

- `backend/app/services/preprocess.py`

实际实现主要在：

- `backend/app/services/preprocess_pipeline.py`
- `backend/app/services/preprocess_support.py`

### 4.2 总体阶段

可以把当前构建流程拆成两个大阶段：

1. 原文压缩与 chunk 摘要阶段
2. 全书综合与结构化知识对象生成阶段

`rebuild_knowledge.py` 也是按这个思路组织的。

## 5. 阶段一：原文切章、分块、摘要

### 5.1 读取原文

首先会读取 txt 文件，带编码回退逻辑：

- `read_text_with_fallback`

### 5.2 切章

原文会先按章节切分：

- `split_novel_into_chapters`

### 5.3 分块

章节会按以下参数分组成 chunk：

- `chapters_per_chunk`
- `max_chars_per_chunk`

相关函数：

- `group_chapters_into_chunks`
- `prepare_chunk_bundles`

### 5.4 逐 chunk 摘要

每个 chunk 会被送去总结，产出 `ChunkKnowledgeSummary`。

当前 chunk 摘要里不只是普通摘要，还会提取很多结构化字段，例如：

- `summary`
- `story_progress`
- `world_facts`
- `history_facts`
- `power_facts`
- `faction_facts`
- `location_facts`
- `character_facts`
- `key_events`
- `public_channel_hooks`
- `private_channel_hooks`
- `active_characters`
- `present_locations`
- `usable_for`

这些字段定义在：

- `backend/app/models/schemas.py`

生成结果会持续写入：

- `chunk_summaries.ndjson`

对应脚本逻辑：

- `backend/scripts/rebuild_knowledge.py`

### 5.5 构建 condensed artifact

拿到所有 chunk summary 后，会生成 `CondensedArtifact`，这是阶段一的核心结果。

它包含：

- `synopsis`
- `background_digest`
- `narrative_digest`
- `chunk_summaries`
- `batch_summaries`
- `stage_summaries`

函数入口：

- `build_condensed_artifact`

## 6. 层级摘要：chunk -> batch -> stage

当前版本除了 chunk 级摘要，还会继续构建两层摘要：

1. batch 层
2. stage 层

作用：

- 让 RAG 在运行时可以检索更粗粒度的剧情卡片
- 给全书综合阶段提供更稳定的摘要输入
- 给 opening / action_validation / lore_lookup 等用途提供不同层级的上下文

相关逻辑在：

- `backend/app/services/preprocess_pipeline.py`

典型函数：

- `_ensure_hierarchical_layers`
- `_build_hierarchical_layers_sync`
- `_append_hierarchy_rag_chunks`

## 7. 阶段二：全书综合与结构化知识生成

### 7.1 全书综合

阶段二会把阶段一的 condensed artifact 再送入全书综合流程，生成 `synthesis_payload`。

它会汇总出：

- 世界设定
- 力量体系
- 角色 roster
- factions
- locations
- 时间线
- event templates
- game nodes 等

关键函数：

- `synthesize_global_knowledge_sync`
- `_synthesize_global_knowledge`

### 7.2 构建 NovelKnowledge

最终通过：

- `build_novel_knowledge_from_payload`

把 condensed + synthesis payload 组装成一个完整的 `NovelKnowledge`。

这一步会生成项目运行时依赖的核心结构，包括：

- `world`
- `power_system`
- `timeline`
- `characters`
- `factions`
- `locations`
- `event_templates`
- `game_nodes`
- `event_windows`
- `event_history_graph`
- `rag_chunks`
- `world_graph`
- `layered_rag`

主要代码在：

- `backend/app/services/preprocess_pipeline.py`

## 8. 事件相关结构

### 8.1 EventTemplate

这是运行时事件的模板层，描述一个事件的目标、地点、相关角色、可用动作等。

### 8.2 GameNode

这是更细粒度的可玩节点，用于从某个事件里切出一个更具体的切入点。

### 8.3 EventWindow

这是当前运行时非常重要的一层。它把事件关联到一批 chunk 窗口，用于：

- 选开局
- 提供原文片段
- 构造 `event_source_blocks`
- 形成事件切入上下文

### 8.4 EventHistoryGraph

这是事件之间的历史推进图，用于：

- 开局时优先从 entry event 中挑切入点
- 玩家行动后从当前事件跳到后续事件
- 支持 good / neutral / bad 分支推进

构建函数：

- `_build_event_history_graph`

## 9. RAG 知识块是怎么来的

### 9.1 原始 rag_chunks

基础 `rag_chunks` 来源于 chunk summary、角色、地点、势力、事件模板等结构化信息。

相关函数：

- `_build_rag_chunks_v2`

### 9.2 层级 rag chunk

在基础块之上，还会额外生成：

- `batch::<batch_id>`
- `stage::<stage_id>`

这些层级块会一起放进 `rag_chunks`。

### 9.3 layered_rag 索引

为了让运行时检索不要全库裸查，会再构建 `LayeredRagIndex`，里面包含：

- `layers`
- `chunk_layers`
- `entity_chunks`
- `event_chunks`
- `location_chunks`
- `faction_chunks`
- `node_to_chunks`
- `event_to_nodes`
- `event_window_chunks`
- `event_to_windows`
- `batch_to_chunks`
- `stage_to_batches`

构建函数：

- `_build_layered_rag_index`

作用：

- 给 `SimpleRAG` 提供候选集过滤
- 给不同用途选择不同 layer
- 支持 event / character / location / node 等定向召回

## 10. world_graph 与 knowledge.db

### 10.1 world_graph

`world_graph` 是内存里的图结构，包含：

- 实体节点
- 实体关系边
- alias 到 canonical entity 的映射

它在运行时用于：

- 角色别名对齐
- 力量体系识别
- 图邻居扩展

### 10.2 knowledge.db

除了 JSON 文件，构建时还会导出 SQLite 数据库：

- `knowledge.db`

导出函数：

- `export_knowledge_db`

位置：

- `backend/app/services/knowledge_db.py`

数据库内保存了很多运行时和诊断时可用的表，例如：

- `rag_chunks`
- `event_history_nodes`
- `event_history_edges`
- 角色 / 地点 / 势力 / 节点相关数据

运行时会在有 db 文件时加载 `KnowledgeDb`，用于补充图查询和事件窗口信息。

## 11. 运行时如何加载知识库

服务启动时，`BaseGameService` 会：

1. 从 `rebuild_artifacts/*/knowledge.json` 读取所有知识库
2. 为每本小说创建一个 `SimpleRAG`
3. 如果 `knowledge.db` 存在，则创建 `KnowledgeDb`
4. 放入：
   - `knowledge_index`
   - `rags`
   - `knowledge_dbs`

对应代码：

- `backend/app/services/game_runtime/common.py`

## 12. 失败恢复与 from-chunks 修复

当前知识库脚本支持从已有 `chunk_summaries.ndjson` 重建后续产物。

适用场景：

- chunk 摘要阶段已经跑完，但后续综合失败
- 需要重新生成 `condensed.json`
- 需要重新生成 `knowledge.json`
- 需要重新导出 `knowledge.db`

关键函数：

- `rebuild_from_chunks`

入口参数：

- `--from-chunks`
- `--all-from-chunks`

## 13. 与运行时的关系

知识库构建完成后，运行时最依赖的几类信息是：

### 13.1 事件切入

- `event_templates`
- `game_nodes`
- `event_windows`
- `event_history_graph`

### 13.2 角色与力量体系

- `characters`
- `power_system`
- `world_graph`

### 13.3 RAG

- `rag_chunks`
- `layered_rag`

### 13.4 展示与资料

- `condensed`
- `world`
- `timeline`

## 14. 推荐阅读顺序

如果你要继续改造知识库流程，推荐按这个顺序看代码：

1. `backend/scripts/rebuild_knowledge.py`
2. `backend/app/services/preprocess.py`
3. `backend/app/services/preprocess_pipeline.py`
4. `backend/app/services/preprocess_support.py`
5. `backend/app/models/schemas.py`
6. `backend/app/services/knowledge_db.py`
7. `backend/app/services/rag.py`

## 15. 当前流程的特点

优点：

- 构建产物分层明确，便于中断恢复
- chunk / batch / stage 三层摘要适合运行时检索
- 事件窗口、事件历史图、layered RAG 已经形成运行时友好的结构
- JSON 与 SQLite 双产物兼顾调试与查询

限制：

- 高度依赖 LLM 输出质量
- chunk 摘要失败会影响后续层级与综合质量
- world/event/node 的质量受 prompt 稳定性影响较大
- 构建速度与成本会随原文长度增长明显上升
