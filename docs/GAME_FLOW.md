# 游戏流程说明

本文档说明当前版本的游戏实际是如何运行的，包括请求入口、会话构建、玩家行动裁定、NPC 群聊与私聊，以及运行时各个 agent/skill 的职责分工。

## 1. 总体结构

当前项目不是“多个自治 agent 自己多轮协商推进剧情”的架构，而是：

1. 前端通过 HTTP 或流式接口发起请求。
2. FastAPI 路由把请求交给 `game_service`。
3. `game_service` 调用 `game_runtime` 中的编排逻辑。
4. 编排器按当前场景调用不同的 skill 或 agent 完成子任务。
5. 结果写回 `SessionState`，再返回给前端。

核心入口文件：

- `backend/app/main.py`
- `backend/app/services/game_service.py`
- `backend/app/services/game_runtime/common.py`
- `backend/app/services/game_runtime/gameplay.py`
- `backend/app/services/game_runtime/selection.py`

## 2. 关键运行对象

### 2.1 编排器

真正负责流程控制的是 `BaseGameService` 及其各个 mixin。它负责：

- 加载知识库与会话
- 初始化 RAG
- 选择世界与事件
- 生成开局状态
- 路由玩家行动、群聊、私聊
- 持久化 session 与历史记录

对应文件：

- `backend/app/services/game_runtime/common.py`
- `backend/app/services/game_runtime/gameplay.py`
- `backend/app/services/game_runtime/selection.py`
- `backend/app/services/game_runtime/history.py`

### 2.2 运行时 skill hub

`runtime_skill_hub` 是当前运行时的技能注册中心，不直接保存世界状态，而是为编排器提供专职能力。

注册位置：

- `backend/app/services/skills/hub.py`

当前主要 skill：

- `event_retrieval`
- `power_system`
- `npc_private_chat`
- `group_channel`
- `player_identity`
- `event_selector`

### 2.3 AgentRuntime

`AgentRuntime` 负责玩家行动的“规则裁定 -> 数值裁定 -> 叙事生成”链路。

对应文件：

- `backend/app/services/agent_runtime.py`

它内部可以理解成三段职责：

- `rule_agent`：判断动作是否成立、意图类别、风险
- `director_agent`：给出本回合数值变化
- `narrator_agent`：把结果写成剧情推进文本

它们目前不是三个独立持久存在的类，而是被封装在同一个 orchestrator 里顺序执行。

### 2.4 NpcAgent

`NpcAgent` 负责 NPC 侧的行为组织，包括：

- 根据角色卡构造 `NpcProfile`
- 维护 NPC memory
- 生成私聊回复
- 生成群聊回复
- 给出行动建议
- 在行动后推动 NPC 公共状态变化

对应文件：

- `backend/app/services/npc_agent.py`

## 3. 会话启动流程

### 3.1 请求入口

开始游戏的主要入口：

- `POST /api/game/start`
- `POST /api/game/start-random`
- `POST /api/game/start-random-stream`

路由定义在：

- `backend/app/main.py`

### 3.2 构建 session 的步骤

启动时大致执行以下步骤：

1. 选世界
   - 从已加载的 `NovelKnowledge` 中选中一个世界
2. 选事件与上下文
   - 优先通过事件窗口和事件历史图找到一个可玩的切入点
3. 生成玩家身份
   - 调 `player_identity_generation` skill
4. 生成任务包
   - 包含主线、支线、隐藏目标、截止回合
5. 构造 NPC 档案
   - 调 `NpcAgent.build_profiles`
6. 生成开场文本
   - 自由模式生成 opening scene
   - 固定模式生成固定轮次面板
7. 种子群聊
   - 让当前 active NPC 基于开场上下文生成公共频道发言
8. 持久化 session

主要代码位置：

- `backend/app/services/game_runtime/gameplay.py`
- `backend/app/services/game_runtime/selection.py`
- `backend/app/services/npc_agent.py`
- `backend/app/services/skills/player_identity.py`

## 4. 事件选择与上下文构造

当前版本的切入点选择主要在 `SelectionMixin` 中完成。

### 4.1 事件选择来源

优先级大致如下：

1. 如果存在 `event_history_graph`，优先结合历史图和事件窗口选择入口事件
2. 如果没有历史图，则按事件窗口加权选择
3. 如果仍无可用窗口，则退回 chunk 级别的 fallback 选择

关键代码：

- `backend/app/services/game_runtime/selection.py`

### 4.2 source blocks 的作用

选中事件后，会从相邻 chunk 中抽取一批原文片段形成 `event_source_blocks`，这些内容用于：

- 开局文本生成
- 玩家行动裁定
- 群聊上下文
- 私聊上下文
- NPC 状态推进

## 5. RAG 在运行时的作用

运行时会为每部小说创建一个 `SimpleRAG` 实例。

初始化位置：

- `backend/app/services/game_runtime/common.py`

运行时检索一般不是全库裸查，而是带着以下约束：

- 当前 `event_source_blocks`
- 当前事件 id / 名称
- 相关角色
- 相关地点
- 当前 node id
- `usable_for`
- `layer`

典型使用场景：

- `action_validation`
- `npc_private`
- `npc_public`

相关文件：

- `backend/app/services/rag.py`
- `backend/app/services/skills/event_retrieval.py`

## 6. 玩家行动流程

### 6.1 请求入口

玩家行动走：

- `POST /api/game/action`
- `POST /api/game/action-stream`

### 6.2 自由模式行动链路

自由模式下的典型执行顺序如下：

1. 根据当前 session 与事件构造检索 query
2. 调 `event_retrieval` 拿到动作裁定上下文
3. 调 `AgentRuntime.resolve_turn`
4. `rule_agent` 判断动作是否合理、意图是什么、风险多高
5. `director_agent` 生成 main/hidden 等数值变化
6. `narrator_agent` 生成剧情推进文本
7. 更新 session 中的：
   - `story_updates`
   - `story_summaries`
   - `quests.main_progress`
   - `quests.hidden_progress`
   - `action_results`
8. 调 `NpcAgent.advance_public_state`
9. 调 `NpcAgent.maybe_push_messages`
10. 如达到推进阈值，再尝试走事件历史图推进到下一个事件

主要代码：

- `backend/app/services/game_runtime/gameplay.py`
- `backend/app/services/agent_runtime.py`
- `backend/app/services/npc_agent.py`

### 6.3 固定模式行动链路

固定模式下不走自由输入裁定，而是：

1. 从当前固定轮次中选择一个 option
2. 直接应用 option 的结果文本与数值增量
3. 更新 main/hidden progress
4. 推进固定轮次 cursor
5. 到达结算条件时直接生成结算

主要代码：

- `backend/app/services/game_runtime/gameplay.py`

## 7. NPC 群聊流程

### 7.1 请求入口

群聊走：

- `POST /api/game/group-chat`
- `POST /api/game/group-chat-stream`

### 7.2 执行顺序

1. 玩家群聊消息先写入 `session.group_messages`
2. 根据当前事件做一次 `npc_public` 检索
3. `NpcAgent.group_reply` 选出当前 active NPC
4. 对每个 active NPC 调 `group_channel_decision` skill
5. 使用 `asyncio.gather` 并发生成多条 NPC 公共回复
6. 把回复写回 `session.group_messages`
7. 可能附带生成一些私聊推送

这部分是当前系统里最像“多个角色并行响应同一触发”的地方。

相关文件：

- `backend/app/services/game_runtime/common.py`
- `backend/app/services/npc_agent.py`
- `backend/app/services/skills/group_channel.py`

## 8. NPC 私聊流程

### 8.1 请求入口

私聊走：

- `POST /api/game/chat`
- `POST /api/game/chat-stream`

### 8.2 执行顺序

1. 检查 NPC 是否可私聊且处于 active
2. 针对该 NPC 做一次 `npc_private` 检索
3. 调 `NpcAgent.private_reply`
4. `NpcAgent.private_reply` 再调用 `npc_private_chat` skill
5. skill 使用以下输入构造 prompt：
   - NPC profile
   - NPC memory
   - 当前 session 事件
   - 检索上下文
   - 玩家私聊消息
6. 生成回复并更新 memory
7. 写回 `session.dm_history`

相关文件：

- `backend/app/services/game_runtime/common.py`
- `backend/app/services/npc_agent.py`
- `backend/app/services/skills/npc_private_chat.py`

## 9. 当前有哪些“agent”

如果按职责拆分，当前运行时主要有以下 agent/skill：

### 9.1 玩家行动链

- `rule_agent`
- `director_agent`
- `narrator_agent`

都封装在：

- `backend/app/services/agent_runtime.py`

### 9.2 NPC 侧

- `group_channel_decision`
- `npc_private_chat`

### 9.3 开局与辅助

- `player_identity_generation`
- `event_retrieval`
- `power_system`
- `event_node_selection`

### 9.4 编排者

- `game_service / game_runtime`
- `NpcAgent`

这些对象负责调度，不直接等价于“独立人格 agent”。

## 10. 交互模式总结

当前系统主要有 3 种交互模式：

### 10.1 串行管线

玩家行动最典型：

`RAG -> rule -> director -> narrator -> NPC state update`

### 10.2 并行响应

群聊最典型：

`同一条触发消息 -> 多个 NPC 并发生成发言 -> 汇总回频道`

### 10.3 编排式调用

开局最典型：

`选事件 -> 生成人物 -> 生成任务 -> 构建 NPC -> 生成开场`

每一步拿到的是结构化结果，不是前一个 agent 的“思维过程”。

## 11. 当前架构的特点

优点：

- 可控，容易调试
- session 状态集中，持久化清晰
- RAG、行动裁定、NPC 对话已经拆出独立职责
- 可逐步替换某一段，不必整体推翻

限制：

- 真正的 agent 间协商很少，更多是 orchestrator 串联
- NPC 之间不会多轮互相读取彼此回复后再继续讨论
- 行动链的“规则 / 导演 / 叙事”仍共用一个大 orchestrator
- 世界推进仍以 session 为中心，而不是事件图上的自治 actor 驱动

## 12. 建议阅读顺序

如果要继续改造运行时，推荐按以下顺序读代码：

1. `backend/app/main.py`
2. `backend/app/services/game_runtime/common.py`
3. `backend/app/services/game_runtime/selection.py`
4. `backend/app/services/game_runtime/gameplay.py`
5. `backend/app/services/agent_runtime.py`
6. `backend/app/services/npc_agent.py`
7. `backend/app/services/skills/*.py`
8. `backend/app/services/rag.py`

